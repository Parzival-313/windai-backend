"""MCP site-design tools (part 3): same rules as the chat assistant. New sites only, no edits,
delete = a proposal only the user applies (there is no MCP apply tool)."""

import pytest

from app.services import site_service
from tests.test_mcp_yield_docs_rank import _error, _ok

DESIGN_TOOLS = {
    "suggest_site_locations",
    "check_location",
    "suggest_site_changes",
    "create_best_site",
    "create_site_variant",
    "merge_sites",
    "propose_delete_site",
}


@pytest.fixture
def seeded(db, admin_user):
    return {s.name: s for s, _ in site_service.seed_bd_sites(db, admin_user)}


def _tools(client, auth):
    from tests.test_mcp_yield_docs_rank import _rpc

    return {t["name"]: t for t in _rpc(client, auth, "tools/list", {})["tools"]}


def test_design_tools_are_listed_with_honest_hints(client, auth_headers):
    tools = _tools(client, auth_headers)
    assert set(tools) >= DESIGN_TOOLS
    assert not {"apply_proposal", "delete_site", "update_site"} & set(tools)
    for name in ("suggest_site_locations", "suggest_site_changes"):
        assert tools[name]["annotations"]["readOnlyHint"] is True
    for name in ("create_best_site", "create_site_variant", "merge_sites"):
        assert tools[name]["annotations"]["readOnlyHint"] is False
        assert tools[name]["annotations"]["destructiveHint"] is False
    for tool in tools.values():
        assert "ctx" not in tool["inputSchema"].get("properties", {})


def test_suggest_and_create_best_site(client, auth_headers, seeded):
    out = _ok(client, auth_headers, "suggest_site_locations", {"region": "bay_of_bengal"})
    top = out["candidates"][0]
    made = _ok(client, auth_headers, "create_best_site", {})
    assert made["site"]["origin"] == "assistant"
    assert made["site"]["turbine_class_id"] == top["turbine_class_id"]
    assert "site_action" not in made and "turbines" not in made["site"]


def test_variant_by_name_leaves_the_sample_site_alone(client, auth_headers, seeded):
    cox = seeded["Cox's Bazar"]
    before = client.get(f"/api/v1/sites/{cox.id}", headers=auth_headers).json()
    made = _ok(
        client,
        auth_headers,
        "create_site_variant",
        {"site_name": "Cox Bazar", "turbine_class_id": "g62", "count": 20},
    )
    assert made["action"] == "variant" and made["site"]["site_id"] != str(cox.id)
    after = client.get(f"/api/v1/sites/{cox.id}", headers=auth_headers).json()
    assert {k: v for k, v in after.items() if k != "updatedAt"} == {
        k: v for k, v in before.items() if k != "updatedAt"
    }


def test_merge_far_sites_is_a_tool_error(client, auth_headers, seeded):
    text = _error(client, auth_headers, "merge_sites", {"site_ids": ["Teknaf", "Sirajganj"]})
    assert "MERGE_NOT_POSSIBLE" in text


def test_delete_is_only_a_proposal(client, auth_headers, seeded):
    assert "SITE_PROTECTED" in _error(
        client, auth_headers, "propose_delete_site", {"site_name": "Teknaf"}
    )
    made = _ok(client, auth_headers, "create_best_site", {"name": "Temp AI"})
    sid = made["site"]["site_id"]
    out = _ok(client, auth_headers, "propose_delete_site", {"site_id": sid})
    assert out["proposed_only"] is True and out["proposal_id"] and "user" in out["how_to_apply"]
    assert client.get(f"/api/v1/sites/{sid}", headers=auth_headers).status_code == 200


def test_mcp_create_site_marks_the_site_as_assistant_made(client, auth_headers):
    out = _ok(client, auth_headers, "create_site", {"lat": 21.5, "lon": 91.9})
    assert out["site"]["origin"] == "assistant"
