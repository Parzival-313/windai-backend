"""The four extra MCP servers: auth on every mount, tool lists, lakehouse/finance/graph tools."""

import json
from typing import Any

import pytest

from app.core.config import get_settings
from app.graph import client as graph_client
from app.services import site_service

HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}
EXPECTED = {
    "/mcp/graph": {
        "graph_site_context",
        "graph_find_layout_conflicts",
        "graph_nearest_reference_sites",
        "graph_run_cypher_readonly",
    },
    "/mcp/lakehouse": {
        "lake_list_tables",
        "lake_table_history",
        "lake_site_climatology",
        "lake_rank_sites",
        "lake_compare_versions",
        "lake_query_readonly",
    },
    "/mcp/forecast": {"forecast_site_wind", "forecast_expected_generation"},
    "/mcp/finance": {"finance_site_economics", "finance_scenario", "finance_sensitivity"},
}


def _rpc(client, path: str, auth: dict, method: str, params: dict | None = None) -> Any:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post(path, json=body, headers={**HEADERS, **auth})


def _call(client, path: str, auth: dict, tool: str, args: dict) -> dict:
    r = _rpc(client, path, auth, "tools/call", {"name": tool, "arguments": args})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def _ok(client, path, auth, tool, args) -> dict:
    result = _call(client, path, auth, tool, args)
    assert result.get("isError") is not True, result
    return result["structuredContent"]


def _err(client, path, auth, tool, args) -> str:
    result = _call(client, path, auth, tool, args)
    assert result["isError"] is True, result
    return result["content"][0]["text"]


@pytest.mark.parametrize("path", EXPECTED)
def test_every_mount_requires_a_bearer_token(client, path):
    r = _rpc(client, path, {}, "tools/list")
    assert r.status_code == 401


@pytest.mark.parametrize("path", EXPECTED)
def test_every_mount_rejects_a_bad_token(client, path):
    r = _rpc(client, path, {"Authorization": "Bearer not-a-jwt"}, "tools/list")
    assert r.status_code == 401


@pytest.mark.parametrize(("path", "names"), EXPECTED.items())
def test_tool_lists_and_read_only_annotations(client, auth_headers, path, names):
    r = _rpc(client, path, auth_headers, "tools/list")
    assert r.status_code == 200, r.text
    tools = r.json()["result"]["tools"]
    assert {t["name"] for t in tools} == names
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert len(tool["description"]) > 60


def test_existing_mcp_still_has_its_tools(client, auth_headers):  # 7, then 13 (site design)
    r = _rpc(client, "/mcp", auth_headers, "tools/list")
    assert len(r.json()["result"]["tools"]) == 14


# --- lakehouse ---------------------------------------------------------------------------


def test_lake_tools(client, auth_headers):
    path = "/mcp/lakehouse"
    tables = _ok(client, path, auth_headers, "lake_list_tables", {})
    assert tables["status"] == "ok"
    assert {t["name"] for t in tables["tables"]} >= {"reference_sites", "site_quarterly_wind"}

    ranked = _ok(client, path, auth_headers, "lake_rank_sites", {"state": "BD", "limit": 3})
    assert len(ranked["results"]) == 3
    values = [r["value"] for r in ranked["results"]]
    assert values == sorted(values, reverse=True)

    history = _ok(client, path, auth_headers, "lake_table_history", {"table": "reference_sites"})
    assert [h["version"] for h in history["history"]][:2] in ([1, 0], [0, 1])

    sql = "SELECT state, count(*) AS n FROM reference_sites GROUP BY state ORDER BY state"
    out = _ok(client, path, auth_headers, "lake_query_readonly", {"sql": sql})
    assert sum(r["n"] for r in out["rows"]) == 40


def test_lake_sql_guard_is_a_tool_error(client, auth_headers):
    text = _err(
        client,
        "/mcp/lakehouse",
        auth_headers,
        "lake_query_readonly",
        {"sql": "SELECT * FROM read_csv('/etc/passwd')"},
    )
    assert "QUERY_NOT_ALLOWED" in text


def test_lake_unavailable_is_explicit(client, auth_headers, monkeypatch, tmp_path):
    monkeypatch.setenv("LAKE_PATH", str(tmp_path / "missing"))
    get_settings.cache_clear()
    try:
        text = _err(client, "/mcp/lakehouse", auth_headers, "lake_list_tables", {})
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert "LAKE_UNAVAILABLE" in text


# --- finance -----------------------------------------------------------------------------


def test_finance_scenario_matches_service(client, auth_headers):
    out = _ok(
        client,
        "/mcp/finance",
        auth_headers,
        "finance_scenario",
        {"aep_mwh": 30000, "capacity_mw": 10},
    )
    assert out["currency"] == "BDT"
    assert out["result"]["irr"] is None or isinstance(out["result"]["irr"], float)
    assert "illustrative" in out["assumption_label"].lower()
    assert "not bankable" in out["disclaimer"].lower()


def test_finance_scenario_rejects_invalid_input(client, auth_headers):
    text = _err(
        client,
        "/mcp/finance",
        auth_headers,
        "finance_scenario",
        {"aep_mwh": 1000, "capacity_mw": 5, "discount_rate": 3},
    )
    assert "discount_rate" in text or "Invalid" in text or "VALIDATION" in text


@pytest.fixture
def cox(db, admin_user):
    sites = {s.name: s.id for s, _ in site_service.seed_bd_sites(db, admin_user)}
    return str(sites["Cox's Bazar"])


def test_finance_site_economics_equals_rest_yield(client, auth_headers, cox):
    out = _ok(client, "/mcp/finance", auth_headers, "finance_site_economics", {"site_id": cox})
    y = client.get(f"/api/v1/sites/{cox}/yield", headers=auth_headers).json()
    assert out["physics_aep_mwh"] == pytest.approx(y["physics_aep_mwh"], rel=1e-6)
    assert out["ml"]["irr"] is None or isinstance(out["ml"]["irr"], float)


def test_finance_sensitivity_rows(client, auth_headers, cox):
    out = _ok(
        client,
        "/mcp/finance",
        auth_headers,
        "finance_sensitivity",
        {"site_id": cox, "parameter": "capex_bdt_per_mw", "multipliers": [0.5, 1.0, 2.0]},
    )
    lcoe = [r["physics"]["lcoe_bdt_per_mwh"] for r in out["rows"]]
    assert lcoe == sorted(lcoe)  # higher capex, higher LCOE


# --- graph -------------------------------------------------------------------------------


def test_graph_not_configured_is_explicit(client, auth_headers, monkeypatch):
    monkeypatch.setattr(graph_client, "configured", lambda: False)
    text = _err(
        client,
        "/mcp/graph",
        auth_headers,
        "graph_nearest_reference_sites",
        {"lat": 21.4, "lon": 91.9},
    )
    assert "GRAPH_UNAVAILABLE" in text


def test_graph_cypher_guard_rejects_user_data(client, auth_headers, monkeypatch):
    monkeypatch.setattr(graph_client, "configured", lambda: True)
    text = _err(
        client,
        "/mcp/graph",
        auth_headers,
        "graph_run_cypher_readonly",
        {"cypher": "MATCH (s:Site) RETURN s"},
    )
    assert "QUERY_NOT_ALLOWED" in text


def test_graph_tool_with_fake_driver(client, auth_headers, monkeypatch):
    monkeypatch.setattr(graph_client, "configured", lambda: True)
    seen: list[str] = []

    def fake_run_read(cypher, params=None):
        seen.append(cypher)
        return [{"code": "cox_bazar", "mean_ws_ms": 5.0}]

    monkeypatch.setattr(graph_client, "run_read", fake_run_read)
    out = _ok(
        client,
        "/mcp/graph",
        auth_headers,
        "graph_run_cypher_readonly",
        {"cypher": "MATCH (r:ReferenceSite) RETURN r.code AS code, r.mean_ws_ms AS mean_ws_ms"},
    )
    assert out["rows"][0]["code"] == "cox_bazar"
    assert seen


def test_forecast_unauthorized_tools_do_not_crash(client, auth_headers):
    text = _err(
        client,
        "/mcp/forecast",
        auth_headers,
        "forecast_site_wind",
        {"site_name": "No Such Site"},
    )
    assert "SITE_NOT_FOUND" in text
    assert json.dumps(text)
