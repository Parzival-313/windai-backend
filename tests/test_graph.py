"""Neo4j layer with a fake driver: Cypher guard, owner scoping, typed errors, loader idempotence.

No live Neo4j is used here, so the Cypher text itself is NOT verified against a real server.
"""

import uuid

import pytest

from app.core.errors import GraphUnavailableError, NotFoundError, QueryNotAllowedError
from app.graph import client, loader, service


@pytest.fixture
def fake(monkeypatch):
    calls: list[tuple[str, dict]] = []
    state = {"rows": []}

    def run_read(cypher, params=None):
        calls.append((cypher, params or {}))
        return state["rows"]

    monkeypatch.setattr(client, "configured", lambda: True)
    monkeypatch.setattr(client, "run_read", run_read)
    return calls, state


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (r:ReferenceSite) RETURN r.code",
        "MATCH (r:ReferenceSite {state: 'BD'}) RETURN r.code, r.mean_ws_ms ORDER BY r.mean_ws_ms",
        "MATCH (c:TurbineClass) RETURN c.name",
        "MATCH (r:ReferenceSite) WHERE r.name = 'a;b' RETURN count(r)",
    ],
)
def test_validator_accepts_public_reference_queries(cypher):
    assert service.validate_cypher(cypher)


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (s:Site) RETURN s",
        "MATCH (t:Turbine) RETURN t",
        "MATCH (n) RETURN n",
        "MATCH (s:Site)-[:USES_CLASS]->(c:TurbineClass) RETURN s",
        "MATCH (r:ReferenceSite) RETURN labels(r)",
        "MATCH (r:ReferenceSite) DETACH DELETE r",
        "CREATE (r:ReferenceSite {code: 'x'})",
        "MATCH (r:ReferenceSite) SET r.name = 'x' RETURN r",
        "MATCH (r:ReferenceSite) RETURN r; MATCH (s:Site) RETURN s",
        "CALL db.labels()",
        "MATCH (r:ReferenceSite) CALL { MATCH (s:Site) RETURN s } RETURN r",
        "LOAD CSV FROM 'file:///etc/passwd' AS l RETURN l",
        "MATCH (r:ReferenceSite:Site) RETURN r",
        "",
    ],
)
def test_validator_rejects(cypher):
    with pytest.raises(QueryNotAllowedError):
        service.validate_cypher(cypher)


def test_run_cypher_caps_rows_and_flags_truncation(fake):
    _, state = fake
    state["rows"] = [{"code": f"s{i}"} for i in range(500)]
    out = service.run_cypher_readonly("MATCH (r:ReferenceSite) RETURN r.code AS code")
    assert out["count"] <= 200
    assert out["truncated"] is True


def test_not_configured_is_typed_error(monkeypatch):
    monkeypatch.setattr(client, "configured", lambda: False)
    with pytest.raises(GraphUnavailableError):
        client.run_read("MATCH (r:ReferenceSite) RETURN r")
    assert client.status() == "not_configured"


def test_site_context_is_owner_scoped_and_missing_site_is_typed(fake):
    calls, state = fake
    owner, site = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(NotFoundError) as exc:
        service.site_context(owner, site)
    assert exc.value.code == "SITE_NOT_IN_GRAPH"
    assert calls[0][1]["owner_id"] == str(owner)
    assert calls[0][1]["site_id"] == str(site)


def test_layout_conflicts_needs_a_class_for_default_spacing(fake):
    _, state = fake
    state["rows"] = [{"model": "x", "rotor_d_m": None}]
    with pytest.raises(QueryNotAllowedError):
        service.layout_conflicts(uuid.uuid4(), uuid.uuid4())


def test_loader_is_idempotent_merge_only():
    statements = [v for k, v in vars(loader).items() if k.isupper() and isinstance(v, str)]
    merges = [s for s in statements if "MERGE" in s]
    assert merges, "loader must use MERGE so a re-run does not duplicate nodes"
    assert not any("CREATE (" in s for s in statements)
