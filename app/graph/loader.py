"""Load AEOLUS data into Neo4j (operator command: `python -m app.cli load-graph`).

Sources (real data only): Postgres `sites`, `turbines`, `turbine_classes`, and
`app/data/reference_sites.json` (40 reference rows). Every write is a MERGE, so running the
loader twice leaves identical counts.

Graph model
    (:Site {id, owner_id, name, lat, lon, radius_m, model, layout_dir, n_turbines})
    (:Turbine {id, label, lat, lon, manual, outside})
    (:TurbineClass {id, name, rotor_d_m, hub_h_m, rated_kw})
    (:ReferenceSite {code, name, state, is_labelled, lat, lon, mean_ws_ms, weibull_a, weibull_k})
    (Site)-[:HAS_TURBINE]->(Turbine)
    (Site)-[:USES_CLASS]->(TurbineClass)
    (Site)-[:MATCHED_REFERENCE {distance_m}]->(ReferenceSite)    same nearest-reference rule as
                                                                  GET /sites/{id}/resource
Only what the data supports is modelled: no substations or maritime zones.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.graph import client
from app.models.site import Site
from app.models.turbine_class import TurbineClass
from app.services import resource_service, site_service

CONSTRAINTS = (
    "CREATE CONSTRAINT site_id IF NOT EXISTS FOR (n:Site) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT turbine_id IF NOT EXISTS FOR (n:Turbine) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT class_id IF NOT EXISTS FOR (n:TurbineClass) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT ref_code IF NOT EXISTS FOR (n:ReferenceSite) REQUIRE n.code IS UNIQUE",
)

MERGE_CLASSES = """
UNWIND $rows AS r
MERGE (c:TurbineClass {id: r.id})
SET c.name = r.name, c.rotor_d_m = r.rotor_d_m, c.hub_h_m = r.hub_h_m, c.rated_kw = r.rated_kw
"""
MERGE_REFERENCES = """
UNWIND $rows AS r
MERGE (n:ReferenceSite {code: r.code})
SET n.name = r.name, n.state = r.state, n.is_labelled = r.is_labelled, n.lat = r.lat,
    n.lon = r.lon, n.mean_ws_ms = r.mean_ws_ms, n.weibull_a = r.weibull_a,
    n.weibull_k = r.weibull_k
"""
MERGE_SITES = """
UNWIND $rows AS r
MERGE (s:Site {id: r.id})
SET s.owner_id = r.owner_id, s.name = r.name, s.lat = r.lat, s.lon = r.lon,
    s.radius_m = r.radius_m, s.model = r.model, s.layout_dir = r.layout_dir,
    s.n_turbines = r.n_turbines
WITH s, r
MATCH (c:TurbineClass {id: r.model})
MERGE (s)-[:USES_CLASS]->(c)
WITH s, r
MATCH (ref:ReferenceSite {code: r.ref_code})
MERGE (s)-[m:MATCHED_REFERENCE]->(ref)
SET m.distance_m = r.ref_distance_m
"""
MERGE_TURBINES = """
UNWIND $rows AS r
MATCH (s:Site {id: r.site_id})
MERGE (t:Turbine {id: r.id})
SET t.label = r.label, t.lat = r.lat, t.lon = r.lon, t.manual = r.manual, t.outside = r.outside
MERGE (s)-[:HAS_TURBINE]->(t)
"""
# Rows removed in Postgres are removed here too, so the graph mirrors the source.
PRUNE = (
    "MATCH (t:Turbine) WHERE NOT t.id IN $turbine_ids DETACH DELETE t",
    "MATCH (s:Site) WHERE NOT s.id IN $site_ids DETACH DELETE s",
)
COUNT_NODES = "MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY label"
COUNT_RELS = "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY type"


def collect(db: Session) -> dict[str, list[dict[str, Any]]]:
    """Read everything to load from Postgres and the reference JSON (no Neo4j access)."""
    classes = [
        {
            "id": c.id,
            "name": c.name,
            "rotor_d_m": c.rotor_d_m,
            "hub_h_m": c.hub_h_m,
            "rated_kw": c.rated_kw,
        }
        for c in db.scalars(select(TurbineClass)).all()
    ]
    references = [
        {
            "code": r.code,
            "name": r.name,
            "state": r.state,
            "is_labelled": r.is_labelled,
            "lat": r.lat,
            "lon": r.lon,
            "mean_ws_ms": r.mean_ws_ms,
            "weibull_a": r.weibull_a,
            "weibull_k": r.weibull_k,
        }
        for r in resource_service.load_reference_sites()
    ]
    sites: list[dict[str, Any]] = []
    turbines: list[dict[str, Any]] = []
    for s in db.scalars(select(Site)).all():
        out = site_service.site_out(s)
        ref, dist = resource_service.find_nearest_reference(out.lat, out.lon)
        sites.append(
            {
                "id": str(s.id),
                "owner_id": str(s.owner_id),
                "name": out.name,
                "lat": out.lat,
                "lon": out.lon,
                "radius_m": out.radius,
                "model": out.model,
                "layout_dir": out.layout_dir,
                "n_turbines": len(out.turbines),
                "ref_code": ref.code,
                "ref_distance_m": dist,
            }
        )
        turbines.extend(
            {
                "id": f"{s.id}:{t.id}",
                "site_id": str(s.id),
                "label": t.id,
                "lat": t.lat,
                "lon": t.lon,
                "manual": t.manual,
                "outside": t.outside,
            }
            for t in out.turbines
        )
    return {"classes": classes, "references": references, "sites": sites, "turbines": turbines}


def load_graph(db: Session) -> dict[str, Any]:
    """Idempotently load the graph; return node and relationship counts read back from Neo4j."""
    data = collect(db)
    for statement in CONSTRAINTS:
        client.run_write(statement)
    client.run_write(MERGE_CLASSES, {"rows": data["classes"]})
    client.run_write(MERGE_REFERENCES, {"rows": data["references"]})
    client.run_write(MERGE_SITES, {"rows": data["sites"]})
    client.run_write(MERGE_TURBINES, {"rows": data["turbines"]})
    client.run_write(PRUNE[0], {"turbine_ids": [t["id"] for t in data["turbines"]]})
    client.run_write(PRUNE[1], {"site_ids": [s["id"] for s in data["sites"]]})
    return {
        "nodes": {r["label"]: r["n"] for r in client.run_read(COUNT_NODES)},
        "relationships": {r["type"]: r["n"] for r in client.run_read(COUNT_RELS)},
    }
