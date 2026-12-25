"""Graph queries over the AEOLUS knowledge graph (read-only, owner-scoped).

Site and turbine data belong to a user, so every site-scoped query filters on `owner_id`.
The free-form Cypher tool is deliberately limited to the PUBLIC part of the graph
(`ReferenceSite` and `TurbineClass` nodes): it cannot name or traverse `Site` / `Turbine`
nodes or any relationship, so one user can never read another user's sites through it.
"""

import math
import re
import uuid
from typing import Any

from app.core.errors import NotFoundError, QueryNotAllowedError
from app.graph import client
from app.schemas.resource import DEMO_DISCLAIMER

MAX_FREEFORM_ROWS = 200
PUBLIC_LABELS = {"ReferenceSite", "TurbineClass"}

SITE_CONTEXT = """
MATCH (s:Site {id: $site_id, owner_id: $owner_id})
OPTIONAL MATCH (s)-[:USES_CLASS]->(c:TurbineClass)
OPTIONAL MATCH (s)-[m:MATCHED_REFERENCE]->(r:ReferenceSite)
OPTIONAL MATCH (s)-[:HAS_TURBINE]->(t:Turbine)
WITH s, c, m, r, t ORDER BY t.label
RETURN s{.id, .name, .lat, .lon, .radius_m, .model, .layout_dir, .n_turbines} AS site,
       c{.id, .name, .rotor_d_m, .hub_h_m, .rated_kw} AS turbine_class,
       r{.code, .name, .state, .is_labelled, .mean_ws_ms, .weibull_a, .weibull_k} AS reference,
       m.distance_m AS reference_distance_m,
       collect(t{.label, .lat, .lon, .manual, .outside}) AS turbines
"""

LAYOUT_CONFLICTS = """
MATCH (s:Site {id: $site_id, owner_id: $owner_id})-[:HAS_TURBINE]->(a:Turbine)
MATCH (s)-[:HAS_TURBINE]->(b:Turbine)
WHERE a.label < b.label
WITH s, a, b, point.distance(point({latitude: a.lat, longitude: a.lon}),
                             point({latitude: b.lat, longitude: b.lon})) AS d
WHERE d < $min_spacing_m
RETURN a.label AS turbine_a, b.label AS turbine_b, d AS distance_m, s.model AS model
ORDER BY d, turbine_a, turbine_b
LIMIT $limit
"""

SITE_EXISTS = """
MATCH (s:Site {id: $site_id, owner_id: $owner_id})
OPTIONAL MATCH (s)-[:USES_CLASS]->(c:TurbineClass)
RETURN s.model AS model, c.rotor_d_m AS rotor_d_m
"""
DEFAULT_SPACING_ROTOR_DIAMETERS = 3.0

NEAREST_REFERENCES = """
MATCH (r:ReferenceSite)
WHERE $state IS NULL OR r.state = $state
WITH r, point.distance(point({latitude: $lat, longitude: $lon}),
                       point({latitude: r.lat, longitude: r.lon})) AS d
RETURN r.code AS code, r.name AS name, r.state AS state, r.is_labelled AS is_labelled,
       r.mean_ws_ms AS mean_ws_ms, d AS distance_m
ORDER BY d, code
LIMIT $k
"""

_NOT_IN_GRAPH = (
    "This site is not in the graph (or is not yours). The graph is filled by "
    "`python -m app.cli load-graph`; run it after creating or changing sites."
)


def _stamp(**extra: Any) -> dict[str, Any]:
    return {"source": "neo4j", "disclaimer": DEMO_DISCLAIMER, **extra}


def _round(value: Any, digits: int = 1) -> Any:
    return round(value, digits) if isinstance(value, float) else value


def site_context(owner_id: uuid.UUID, site_id: uuid.UUID) -> dict[str, Any]:
    rows = client.run_read(SITE_CONTEXT, {"site_id": str(site_id), "owner_id": str(owner_id)})
    if not rows or rows[0]["site"] is None:
        raise NotFoundError(_NOT_IN_GRAPH, code="SITE_NOT_IN_GRAPH")
    row = rows[0]
    return _stamp(
        site=row["site"],
        turbine_class=row["turbine_class"],
        matched_reference=row["reference"],
        matched_reference_distance_m=_round(row["reference_distance_m"]),
        turbine_count=len(row["turbines"]),
        turbines=row["turbines"],
    )


def layout_conflicts(
    owner_id: uuid.UUID,
    site_id: uuid.UUID,
    *,
    min_spacing_m: float | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Turbine pairs closer than `min_spacing_m` (default 3 rotor diameters of the class)."""
    params = {"site_id": str(site_id), "owner_id": str(owner_id)}
    found = client.run_read(SITE_EXISTS, params)
    if not found:
        raise NotFoundError(_NOT_IN_GRAPH, code="SITE_NOT_IN_GRAPH")
    if min_spacing_m is None:
        rotor_d = found[0]["rotor_d_m"]
        if rotor_d is None:
            raise QueryNotAllowedError(
                "The site's turbine class is not in the graph, so a default spacing cannot be "
                "derived; pass min_spacing_m."
            )
        min_spacing_m = DEFAULT_SPACING_ROTOR_DIAMETERS * float(rotor_d)
        basis = f"{DEFAULT_SPACING_ROTOR_DIAMETERS:g} rotor diameters of class {found[0]['model']}"
    else:
        basis = "requested"
    rows = client.run_read(
        LAYOUT_CONFLICTS, {**params, "min_spacing_m": float(min_spacing_m), "limit": int(limit)}
    )
    pairs = [
        {
            "turbine_a": r["turbine_a"],
            "turbine_b": r["turbine_b"],
            "distance_m": _round(r["distance_m"]),
        }
        for r in rows
    ]
    return _stamp(
        min_spacing_m=_round(min_spacing_m),
        spacing_basis=basis,
        conflict_count=len(pairs),
        conflicts=pairs,
    )


def nearest_reference_sites(
    lat: float, lon: float, *, k: int = 3, state: str | None = None
) -> dict[str, Any]:
    rows = client.run_read(
        NEAREST_REFERENCES,
        {
            "lat": float(lat),
            "lon": float(lon),
            "k": int(k),
            "state": state.upper() if state else None,
        },
    )
    results = [{**r, "distance_m": _round(r["distance_m"])} for r in rows]
    return _stamp(lat=lat, lon=lon, count=len(results), results=results)


# --- guarded free-form Cypher (public graph only) -------------------------------------------

_FORBIDDEN = re.compile(
    r"\b(create|merge|delete|detach|set|remove|drop|call|load|foreach|using|periodic|"
    r"dbms|apoc|constraint|index|grant|deny|revoke|terminate|start|stop|show)\b",
    re.IGNORECASE,
)
_STARTS = re.compile(r"^\s*(match|optional\s+match|with|unwind|return)\b", re.IGNORECASE)
_SUBQUERY = re.compile(r"\b(exists|count|collect)\s*\{", re.IGNORECASE)
_RELATIONSHIP = re.compile(r"-\s*\[|\]\s*-|<-|->|--")
_NODE_PATTERN = re.compile(r"(?<![\w`)\]])\(\s*([^()]*)\)")
_LABEL = re.compile(r":\s*`?(\w+)`?")


def validate_cypher(cypher: str) -> str:
    text = cypher.strip().rstrip(";").strip()
    plain = re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "''", text)
    if not text or ";" in plain:
        raise QueryNotAllowedError("Exactly one Cypher statement is allowed.")
    if not _STARTS.match(text):
        raise QueryNotAllowedError(
            "Only read queries (MATCH / WITH / UNWIND / RETURN) are allowed."
        )
    if _FORBIDDEN.search(plain) or _SUBQUERY.search(plain):
        raise QueryNotAllowedError(
            "The query uses a clause or function that is not allowed (read-only queries only)."
        )
    if _RELATIONSHIP.search(plain):
        raise QueryNotAllowedError(
            "Relationships cannot be traversed here; this tool reads reference data only. Use "
            "graph_site_context for a site's own graph."
        )
    if re.search(r"\blabels\s*\(|\bkeys\s*\(|\bproperties\s*\(", plain, re.IGNORECASE):
        raise QueryNotAllowedError("labels(), keys() and properties() are not allowed.")
    for inner in _NODE_PATTERN.findall(plain):
        labels = set(_LABEL.findall(inner))
        if not labels or not labels <= PUBLIC_LABELS:
            raise QueryNotAllowedError(
                "Every node pattern must carry a label from "
                f"{sorted(PUBLIC_LABELS)}; site and turbine data are not available here.",
                details={"allowed_labels": sorted(PUBLIC_LABELS)},
            )
    return text


def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if hasattr(value, "items"):  # neo4j Node / Relationship
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def run_cypher_readonly(cypher: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    text = validate_cypher(cypher)
    rows = client.run_read(text, params or {})
    truncated = len(rows) > MAX_FREEFORM_ROWS
    rows = [_json_safe(r) for r in rows[:MAX_FREEFORM_ROWS]]
    return _stamp(
        scope="public reference data (ReferenceSite, TurbineClass)",
        count=len(rows),
        truncated=truncated,
        rows=rows,
    )
