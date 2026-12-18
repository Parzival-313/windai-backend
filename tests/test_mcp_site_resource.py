"""MCP tool `get_site_resource` (S7).

The tool calls `resource_service.get_site_resource` (the same code as REST
`GET /api/v1/sites/{id}/resource`), so its result must equal the REST body plus
`status: "ok"`. A site is found by `site_id` or by `site_name` (exact, case-insensitive; a
seeded reference code such as `cox_bazar` also works). Errors are MCP tool errors
(`isError: true`), like create_site's.
"""

import json
import re
import uuid

import pytest

from app.core import security
from app.models.user import User
from app.schemas.sites import SiteCreate
from app.services import site_service
from tests.test_mcp_inspector import needs_docs

MCP = "/mcp"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}
TOOL = "get_site_resource"
COX = "Cox's Bazar"


def _call(client, auth: dict, arguments) -> dict:
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": TOOL, "arguments": arguments},
    }
    r = client.post(MCP, json=body, headers={**HEADERS, **auth})
    assert r.status_code == 200, r.text
    data = r.json()
    assert "error" not in data, data
    return data["result"]


def _ok(client, auth: dict, arguments: dict) -> dict:
    result = _call(client, auth, arguments)
    assert result.get("isError") is not True, result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def _error(client, auth: dict, arguments) -> str:
    result = _call(client, auth, arguments)
    assert result["isError"] is True, result
    assert "structuredContent" not in result or result["structuredContent"] is None
    return result["content"][0]["text"]


def _rest(client, auth: dict, site_id) -> dict:
    r = client.get(f"/api/v1/sites/{site_id}/resource", headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def _make_user(db, email: str) -> User:
    user = User(email=email, password_hash=security.hash_password("another-good-password"))
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def seeded(db, admin_user) -> dict[str, uuid.UUID]:
    """The admin's 10 seeded Bangladesh sites, by name."""
    return {site.name: site.id for site, _ in site_service.seed_bd_sites(db, admin_user)}


# --- schema --------------------------------------------------------------------------


def test_schema_has_site_id_and_site_name_but_no_ctx(client, auth_headers):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    r = client.post(MCP, json=body, headers={**HEADERS, **auth_headers})
    tool = next(t for t in r.json()["result"]["tools"] if t["name"] == TOOL)
    schema = tool["inputSchema"]
    assert schema["type"] == "object"
    assert set(schema["properties"]) == {"site_id", "site_name"}
    assert not schema.get("required")
    for prop in schema["properties"].values():
        # Plain string with "" default: no anyOf/null (simpler for LLM clients).
        assert prop["type"] == "string"
        assert prop["default"] == ""
        assert "anyOf" not in prop
        assert prop["description"]
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["annotations"]["openWorldHint"] is False
    assert tool["title"]
    for needed in ("Use this when", "list_sites", "cox_bazar", "not bankable"):
        assert needed in tool["description"], needed


# --- success: equal to REST ---------------------------------------------------------


def test_by_site_id_equals_rest(client, auth_headers, seeded):
    sid = seeded[COX]
    out = _ok(client, auth_headers, {"site_id": str(sid)})
    rest = _rest(client, auth_headers, sid)
    assert out.pop("status") == "ok"
    assert out == rest
    assert out["site_id"] == str(sid)
    assert out["mean_ws_ms"] == pytest.approx(4.31, abs=0.01)
    assert out["weibull_k"] == pytest.approx(2.15, abs=0.01)
    assert out["matched_reference"]["code"] == "cox_bazar"
    assert out["disclaimer"] == "demo screening data, not bankable"


@pytest.mark.parametrize(
    "name",
    [COX, "cox's bazar", "  COX’S   Bazar  ", "cox_bazar", "COX_BAZAR"],
)
def test_by_site_name_or_code_finds_cox_bazar(client, auth_headers, seeded, name):
    out = _ok(client, auth_headers, {"site_name": name})
    assert out["site_id"] == str(seeded[COX])
    assert out == {"status": "ok", **_rest(client, auth_headers, seeded[COX])}


def test_sirajganj_equals_rest(client, auth_headers, seeded):
    out = _ok(client, auth_headers, {"site_name": "sirajganj"})
    assert out == {"status": "ok", **_rest(client, auth_headers, seeded["Sirajganj"])}
    assert out["matched_reference"]["code"] == "sirajganj"


def test_every_seeded_site_equals_rest(client, auth_headers, seeded):
    for name, sid in seeded.items():
        assert _ok(client, auth_headers, {"site_name": name}) == {
            "status": "ok",
            **_rest(client, auth_headers, sid),
        }, name


def test_user_created_site_by_name(client, admin_user, auth_headers, db):
    site = site_service.create_site(
        db, admin_user, SiteCreate(name="My Coast", lat=21.5, lon=91.9, radius=1800, count=2)
    )
    out = _ok(client, auth_headers, {"site_name": "my coast"})
    assert out == {"status": "ok", **_rest(client, auth_headers, site.id)}


# --- per-user isolation ---------------------------------------------------------------


def test_other_users_site_is_a_tool_error_like_rest_404(client, auth_headers, db, seeded):
    other = _make_user(db, "other@example.com")
    theirs = site_service.create_site(
        db, other, SiteCreate(name="Their Site", lat=22.0, lon=91.0, radius=1500, count=2)
    )
    text = _error(client, auth_headers, {"site_id": str(theirs.id)})
    assert "SITE_NOT_FOUND" in text
    r = client.get(f"/api/v1/sites/{theirs.id}/resource", headers=auth_headers)
    assert r.status_code == 404 and r.json()["error"]["code"] == "SITE_NOT_FOUND"
    # By name: the other user's site name is unknown to the admin.
    assert "SITE_NOT_FOUND" in _error(client, auth_headers, {"site_name": "Their Site"})
    # And the other user does not see the admin's seeded sites.
    other_auth = {"Authorization": f"Bearer {security.create_access_token(other.id)}"}
    assert "SITE_NOT_FOUND" in _error(client, other_auth, {"site_name": COX})
    assert "SITE_NOT_FOUND" in _error(client, other_auth, {"site_id": str(seeded[COX])})
    assert _ok(client, other_auth, {"site_name": "Their Site"})["site_id"] == str(theirs.id)


# --- errors ----------------------------------------------------------------------------


def test_unknown_site_id_is_tool_error(client, auth_headers, seeded):
    text = _error(client, auth_headers, {"site_id": str(uuid.uuid4())})
    assert "SITE_NOT_FOUND" in text


def test_unknown_site_name_is_tool_error(client, auth_headers, seeded):
    text = _error(client, auth_headers, {"site_name": "Atlantis"})
    assert "SITE_NOT_FOUND" in text and "Atlantis" in text and "list_sites" in text


def test_no_sites_at_all_mentions_seed_sites(client, auth_headers, admin_user):
    text = _error(client, auth_headers, {"site_name": "cox_bazar"})
    assert "SITE_NOT_FOUND" in text and "seed-sites" in text


def test_ambiguous_name_is_tool_error_listing_ids(client, admin_user, auth_headers, db):
    ids = [
        site_service.create_site(
            db, admin_user, SiteCreate(name=name, lat=21.5, lon=91.9, radius=1800, count=2)
        ).id
        for name in ("Twin", "twin")
    ]
    text = _error(client, auth_headers, {"site_name": "TWIN"})
    assert "AMBIGUOUS_SITE_NAME" in text
    for sid in ids:
        assert str(sid) in text
    # site_id still works for each of them.
    for sid in ids:
        assert _ok(client, auth_headers, {"site_id": str(sid)})["site_id"] == str(sid)


@pytest.mark.parametrize(
    ("arguments", "needle"),
    [
        ({}, "exactly one of site_id or site_name"),
        ({"site_id": "", "site_name": "  "}, "exactly one of site_id or site_name"),
        ({"site_id": str(uuid.uuid4()), "site_name": COX}, "exactly one of site_id or site_name"),
        ({"site_id": "not-a-uuid"}, "site_id: Input should be a valid UUID (uuid_parsing)"),
        ({"site_id": 12345}, "site_id"),
        ({"site_name": ["Cox's Bazar"]}, "site_name"),
        ({"site_name": "x" * 101}, "site_name"),
        ({"site_id": "a" * 65}, "site_id"),
    ],
)
def test_invalid_arguments_are_tool_errors(client, auth_headers, seeded, arguments, needle):
    text = _error(client, auth_headers, arguments)
    assert needle in text, text


# --- 401 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("authorization", [None, "Bearer not-a-jwt"])
def test_without_valid_token_is_401(client, admin_user, authorization):
    headers = dict(HEADERS)
    if authorization:
        headers["Authorization"] = authorization
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": TOOL, "arguments": {"site_name": COX}},
    }
    r = client.post(MCP, json=body, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    expected = "NOT_AUTHENTICATED" if authorization is None else "INVALID_TOKEN"
    assert r.json()["error"]["code"] == expected


# --- Postman (shared collection, "Shadman - tests") ----------------------------------------

S7_REQUESTS = {
    # name: (JSON-RPC id, arguments)
    "MCP - Call get_site_resource - Cox's Bazar": (21, {"site_id": "{{coxBazarSiteId}}"}),
    "MCP - Call get_site_resource - By Code": (22, {"site_name": "cox_bazar"}),
    "MCP - Call get_site_resource - Sirajganj By Name": (23, {"site_name": "Sirajganj"}),
    "MCP - Call get_site_resource - Unknown Name": (24, {"site_name": "Atlantis"}),
    "MCP - Call get_site_resource - Unknown Id": (
        25,
        {"site_id": "00000000-0000-0000-0000-000000000000"},
    ),
    "MCP - Call get_site_resource - Invalid Id": (26, {"site_id": "not-a-uuid"}),
    "MCP - Call get_site_resource - No Site Given": (27, {}),
    "MCP - Call get_site_resource - No Token": (28, {"site_name": "cox_bazar"}),
}


def _shadman_folder() -> list[dict]:
    from tests.test_mcp_inspector import COLLECTION

    collection = json.loads(COLLECTION.read_text(encoding="utf-8"))
    assert collection["item"][-1]["name"] == "Shadman - tests"
    return collection["item"][-1]["item"]


def _js(req: dict, listen: str) -> str:
    return "\n".join(next(e for e in req["event"] if e["listen"] == listen)["script"]["exec"])


@needs_docs
def test_postman_s7_requests_appended_last_and_wired():
    folder = _shadman_folder()
    names = [r["name"] for r in folder]
    # The S7 block stays in place; later steps (SB1) append after it.
    start = names.index(next(iter(S7_REQUESTS)))
    assert names[start : start + len(S7_REQUESTS)] == list(S7_REQUESTS)
    reqs = {r["name"]: r for r in folder}
    headers = reqs["MCP - List Tools"]["request"]["header"]
    for name, (rid, arguments) in S7_REQUESTS.items():
        req = reqs[name]
        assert req["request"]["url"]["raw"] == "{{baseUrl}}/mcp"
        assert req["request"]["header"] == headers
        body = json.loads(req["request"]["body"]["raw"])
        assert body == {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": TOOL, "arguments": arguments},
        }
        if name.endswith("- No Token"):
            assert req["request"]["auth"] == {"type": "noauth"}
        else:
            assert "auth" not in req["request"]  # inherits the collection Bearer token
        assert "mcpProtocolVersion" in _js(req, "prerequest")
        test_js = _js(req, "test")
        assert "pm.test(" in test_js and "pm.expect(" in test_js
        assert "to.have.status(" in test_js


@needs_docs
def test_postman_s7_success_scripts_compare_with_rest_and_check_the_shipped_keys():
    from app.schemas.resource import SiteResourceOut

    reqs = {r["name"]: r for r in _shadman_folder()}
    keys = sorted(["status", *SiteResourceOut.model_fields])
    for name in list(S7_REQUESTS)[:3]:
        js = _js(reqs[name], "test")
        line = next(ln for ln in js.splitlines() if "to.have.all.keys('status'" in ln)
        assert sorted(re.findall(r"'([a-z_]+)'", line)) == keys, name
        assert "'/resource'" in js and "pm.sendRequest(" in js, name
        assert "delete mcp.status;" in js and "to.eql(res.json())" in js, name
        assert "demo screening data, not bankable" in js, name
        assert "seed-sites" in js and "pm.sendRequest(" in _js(reqs[name], "prerequest"), name
    assert "closeTo(4.31, 0.01)" in _js(reqs["MCP - Call get_site_resource - Cox's Bazar"], "test")
    assert "closeTo(2.15, 0.01)" in _js(reqs["MCP - Call get_site_resource - By Code"], "test")


@needs_docs
def test_postman_s7_error_texts_match_the_server(client, auth_headers, seeded):
    """Each needle the Postman error requests look for is in the real tool-error text."""
    reqs = {r["name"]: r for r in _shadman_folder()}
    for name, (_, arguments) in S7_REQUESTS.items():
        if not any(k in name for k in ("Unknown", "Invalid", "No Site")):
            continue
        text = _error(client, auth_headers, arguments)
        needles = re.findall(r"to\.include\((\".*?\")\);", _js(reqs[name], "test"))
        assert needles, name
        for needle in needles:
            assert json.loads(needle) in text, (name, needle, text)


@needs_docs
def test_postman_s7_values_match_the_server(client, auth_headers, seeded):
    """The Sirajganj / Cox's Bazar numbers the Postman scripts expect hold on the server."""
    cox = _ok(client, auth_headers, {"site_name": "cox_bazar"})
    assert (cox["mean_ws_ms"], cox["weibull_k"]) == (
        pytest.approx(4.31, abs=0.01),
        pytest.approx(2.15, abs=0.01),
    )
    sir = _ok(client, auth_headers, {"site_name": "Sirajganj"})
    assert (sir["mean_ws_ms"], sir["weibull_k"]) == (
        pytest.approx(3.75, abs=0.01),
        pytest.approx(2.10, abs=0.01),
    )
