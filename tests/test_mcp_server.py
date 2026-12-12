"""MCP server at /mcp (Streamable HTTP, stateless, JSON responses, Bearer JWT).

Raw JSON-RPC over HTTP — exactly what any standard MCP client sends — through the FastAPI
TestClient. `client` enters the app lifespan, which starts the MCP session manager.
"""

import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import func, select

from app.core import security
from app.models.site import Site
from app.models.user import User
from app.schemas import sites as site_schemas
from app.schemas.sites import SiteCreate
from app.services import site_service

MCP = "/mcp"
PROTOCOL = "2025-06-18"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
AFTER_INIT = {**HEADERS, "MCP-Protocol-Version": PROTOCOL}
INIT_PARAMS = {
    "protocolVersion": PROTOCOL,
    "capabilities": {},
    "clientInfo": {"name": "pytest", "version": "0"},
}
LIST_SITES = {"name": "list_sites", "arguments": {}}
LIST_CLASSES = {"name": "list_turbine_classes", "arguments": {}}
NEW_SITE = {
    "name": "MCP Created",
    "lat": 21.5,
    "lon": 91.9,
    "radius": 1800,
    "count": 4,
    "model": "g45",
    "layout_dir": 270,
}
CREATE_SITE = {"name": "create_site", "arguments": NEW_SITE}


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _post(client, method: str, params: dict | None = None, *, rid: int = 1, headers=AFTER_INIT):
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    return client.post(MCP, json=body, headers=headers, follow_redirects=False)


def _rpc(
    client, auth: dict, method: str, params: dict | None = None, *, rid: int = 1, headers=AFTER_INIT
):
    r = _post(client, method, params, rid=rid, headers={**headers, **auth})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    data = r.json()
    assert data["jsonrpc"] == "2.0"
    assert data["id"] == rid
    assert "error" not in data, data
    return data["result"]


def _call_list_sites(client, auth: dict) -> dict:
    result = _rpc(client, auth, "tools/call", LIST_SITES, rid=3)
    assert result.get("isError") is not True, result
    # Structured output and the JSON text block carry the same payload.
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def _call_tool(client, auth: dict, name: str, arguments: dict) -> dict:
    """tools/call that must succeed; returns the structured result."""
    result = _rpc(client, auth, "tools/call", {"name": name, "arguments": arguments}, rid=5)
    assert result.get("isError") is not True, result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def _call_tool_error(client, auth: dict, name: str, arguments: dict) -> str:
    """tools/call that must fail as a tool error (isError: true); returns its text."""
    result = _rpc(client, auth, "tools/call", {"name": name, "arguments": arguments}, rid=6)
    assert result["isError"] is True, result
    assert result["content"][0]["type"] == "text"
    return result["content"][0]["text"]


def _site_count(db) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(Site))


def _assert_401(r, code: str) -> None:
    assert r.status_code == 401, r.text
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    assert body["error"]["details"] == {}


def _make_user(db, email: str, *, active: bool = True) -> User:
    user = User(
        email=email, password_hash=security.hash_password("another-good-password"), is_active=active
    )
    db.add(user)
    db.commit()
    return user


# --- success with a valid access token ---------------------------------------------


def test_initialize(client, auth_headers):
    result = _rpc(client, auth_headers, "initialize", INIT_PARAMS, headers=HEADERS)
    assert result["protocolVersion"] == PROTOCOL
    assert result["serverInfo"]["name"] == "aeolus"
    assert "tools" in result["capabilities"]
    assert "not bankable" in result["instructions"]


def test_path_is_exactly_mcp_without_redirect(client, auth_headers):
    # A Mount would 307-redirect /mcp -> /mcp/; clients must not need to follow that.
    r = _post(client, "tools/list", headers={**AFTER_INIT, **auth_headers})
    assert r.status_code == 200, r.text


def test_tools_list_includes_list_sites(client, auth_headers):
    tools = {t["name"]: t for t in _rpc(client, auth_headers, "tools/list", rid=2)["tools"]}
    assert "list_sites" in tools
    tool = tools["list_sites"]
    assert "Use this first" in tool["description"]
    assert tool["inputSchema"]["type"] == "object"
    # The injected `ctx: Context` parameter must not leak into the schema.
    assert tool["inputSchema"].get("properties", {}) == {}
    assert not tool["inputSchema"].get("required")


def test_list_sites_returns_users_sites(client, admin_user, auth_headers, db):
    site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="MCP Site", lat=21.5, lon=91.9, radius=1800, count=4, model="g45"),
    )
    out = _call_list_sites(client, auth_headers)
    assert out["status"] == "ok"
    assert out["count"] == 1
    site = out["sites"][0]
    assert site["name"] == "MCP Site"
    # Same camelCase shape as GET /api/v1/sites.
    assert {"id", "lat", "lon", "radius", "count", "model", "layoutDir", "turbines"} <= set(site)
    assert len(site["turbines"]) == 4


def test_list_sites_empty(client, auth_headers):
    out = _call_list_sites(client, auth_headers)
    assert out == {"status": "ok", "count": 0, "sites": []}


def test_list_sites_returns_only_the_callers_sites(client, admin_user, auth_headers, db):
    # Created before the other user, so the old "oldest active user" fallback would fail this.
    site_service.create_site(
        db, admin_user, SiteCreate(name="Admin Site", lat=21.5, lon=91.9, radius=1800, count=2)
    )
    other = _make_user(db, "other@example.com")
    for name in ("Other A", "Other B"):
        site_service.create_site(
            db, other, SiteCreate(name=name, lat=22.0, lon=91.0, radius=1500, count=3)
        )
    other_auth = _bearer(security.create_access_token(other.id))

    mine = _call_list_sites(client, auth_headers)
    assert [s["name"] for s in mine["sites"]] == ["Admin Site"]

    theirs = _call_list_sites(client, other_auth)
    assert theirs["count"] == 2
    assert sorted(s["name"] for s in theirs["sites"]) == ["Other A", "Other B"]


def test_unknown_tool_is_reported(client, auth_headers):
    r = _post(
        client,
        "tools/call",
        {"name": "no_such_tool", "arguments": {}},
        rid=4,
        headers={**AFTER_INIT, **auth_headers},
    )
    assert r.status_code == 200
    data = r.json()
    # Either a JSON-RPC error or a tool result flagged isError — both tell the client.
    assert "error" in data or data["result"].get("isError") is True


# --- list_turbine_classes ----------------------------------------------------------


def test_tools_list_shows_turbine_and_create_tools(client, auth_headers):
    tools = {t["name"]: t for t in _rpc(client, auth_headers, "tools/list", rid=2)["tools"]}
    assert {"list_sites", "list_turbine_classes", "create_site"} <= set(tools)

    classes = tools["list_turbine_classes"]
    assert "before create_site" in classes["description"]
    assert classes["inputSchema"].get("properties", {}) == {}
    assert not classes["inputSchema"].get("required")
    assert classes["annotations"]["readOnlyHint"] is True

    create = tools["create_site"]
    assert "CHANGES DATA" in create["description"]
    assert "list_turbine_classes" in create["description"]
    assert create["annotations"]["readOnlyHint"] is False
    assert create["annotations"]["destructiveHint"] is False
    schema = create["inputSchema"]
    props = schema["properties"]
    # Same fields as POST /api/v1/sites (layoutDir is spelled layout_dir); no ctx.
    assert set(props) == {"name", "lat", "lon", "radius", "count", "model", "layout_dir"}
    assert sorted(schema["required"]) == ["lat", "lon"]
    s = site_schemas
    assert (props["lat"]["type"], props["lat"]["minimum"], props["lat"]["maximum"]) == (
        "number",
        -s.LAT_ABS_MAX,
        s.LAT_ABS_MAX,
    )
    assert (props["lon"]["minimum"], props["lon"]["maximum"]) == (-s.LON_ABS_MAX, s.LON_ABS_MAX)
    assert (props["radius"]["type"], props["radius"]["minimum"], props["radius"]["maximum"]) == (
        "integer",
        s.RADIUS_MIN_M,
        s.RADIUS_MAX_M,
    )
    assert (props["count"]["minimum"], props["count"]["maximum"]) == (s.COUNT_MIN, s.COUNT_MAX)
    assert (props["layout_dir"]["minimum"], props["layout_dir"]["maximum"]) == (
        0,
        s.LAYOUT_DIR_MAX,
    )
    assert props["name"]["maxLength"] == s.NAME_MAX
    # Defaults are the REST API's own (SiteCreate), not new ones.
    assert {k: props[k]["default"] for k in ("name", "radius", "count", "model", "layout_dir")} == {
        "name": s.DEFAULT_NAME,
        "radius": s.DEFAULT_RADIUS_M,
        "count": s.DEFAULT_COUNT,
        "model": s.DEFAULT_MODEL,
        "layout_dir": s.DEFAULT_LAYOUT_DIR,
    }
    for prop in props.values():
        assert prop["description"]


def test_list_turbine_classes_matches_rest(client, auth_headers):
    out = _call_tool(client, auth_headers, "list_turbine_classes", {})
    assert out["status"] == "ok"
    assert out["count"] == 3
    assert [c["id"] for c in out["turbineClasses"]] == ["g36", "g45", "g62"]
    rest = client.get("/api/v1/turbine-classes", headers=auth_headers)
    assert rest.status_code == 200
    assert out["turbineClasses"] == rest.json()  # same camelCase shape (D, H, rated, vin, ...)


# --- create_site ---------------------------------------------------------------------


def test_create_site_success(client, admin_user, auth_headers, db):
    out = _call_tool(client, auth_headers, "create_site", NEW_SITE)
    assert out["status"] == "ok"
    site = out["site"]
    assert site["name"] == "MCP Created"
    assert (site["lat"], site["lon"], site["radius"], site["count"]) == (21.5, 91.9, 1800, 4)
    assert (site["model"], site["layoutDir"]) == ("g45", 270)
    assert len(site["turbines"]) == 4
    assert site["warnings"] == []

    # Same object as the REST API returns for this id.
    rest = client.get(f"/api/v1/sites/{site['id']}", headers=auth_headers)
    assert rest.status_code == 200
    assert rest.json() == site
    assert [s["id"] for s in client.get("/api/v1/sites", headers=auth_headers).json()] == [
        site["id"]
    ]
    listed = _call_list_sites(client, auth_headers)
    assert [s["id"] for s in listed["sites"]] == [site["id"]]

    # Another user sees neither in MCP nor in REST.
    other = _make_user(db, "other@example.com")
    other_auth = _bearer(security.create_access_token(other.id))
    assert _call_list_sites(client, other_auth)["count"] == 0
    assert client.get("/api/v1/sites", headers=other_auth).json() == []
    assert client.get(f"/api/v1/sites/{site['id']}", headers=other_auth).status_code == 404


def test_create_site_defaults_match_rest(client, auth_headers):
    mcp_site = _call_tool(client, auth_headers, "create_site", {"lat": 21.5, "lon": 91.9})["site"]
    rest = client.post("/api/v1/sites", json={"lat": 21.5, "lon": 91.9}, headers=auth_headers)
    assert rest.status_code == 201, rest.text
    keys = ("name", "radius", "count", "model", "layoutDir", "layoutAligned")
    assert {k: mcp_site[k] for k in keys} == {k: rest.json()[k] for k in keys}


def test_create_site_outside_study_region_warns(client, auth_headers):
    site = _call_tool(client, auth_headers, "create_site", {**NEW_SITE, "lat": 40.0, "lon": 10.0})
    assert [w["code"] for w in site["site"]["warnings"]] == ["OUTSIDE_STUDY_REGION"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"lat": 95}, "lat"),
        ({"lat": -85.5}, "lat"),
        ({"lon": 181}, "lon"),
        ({"lon": -200}, "lon"),
        ({"lat": "north"}, "lat"),
        ({"radius": 100}, "radius"),
        ({"radius": 7000}, "radius"),
        ({"count": 0}, "count"),
        ({"count": 81}, "count"),
        ({"layout_dir": 360}, "layout_dir"),
        ({"name": ""}, "name"),
        ({"name": "x" * 49}, "name"),
    ],
)
def test_create_site_out_of_range_is_tool_error(client, auth_headers, db, change, field):
    # Rejected by the SDK from the input schema, before the tool runs.
    text = _call_tool_error(client, auth_headers, "create_site", {**NEW_SITE, **change})
    assert text.startswith("Error executing tool create_site:")
    assert field in text
    assert _site_count(db) == 0


@pytest.mark.parametrize("missing", ["lat", "lon"])
def test_create_site_missing_required_is_tool_error(client, auth_headers, db, missing):
    args = {k: v for k, v in NEW_SITE.items() if k != missing}
    text = _call_tool_error(client, auth_headers, "create_site", args)
    assert missing in text
    assert "required" in text.lower()
    assert _site_count(db) == 0


def test_create_site_unknown_model_is_tool_error(client, auth_headers, db):
    # Checked by site_service (needs the database), like POST /sites -> 422.
    text = _call_tool_error(client, auth_headers, "create_site", {**NEW_SITE, "model": "g99"})
    assert text == (
        "Error executing tool create_site: Invalid input: "
        "model: Unknown turbine class 'g99'. (unknown_turbine_class)"
    )
    assert _site_count(db) == 0


def test_create_site_blank_name_is_tool_error(client, auth_headers, db):
    # Passes the schema (length 3) but SiteCreate's own validator strips it to empty.
    text = _call_tool_error(client, auth_headers, "create_site", {**NEW_SITE, "name": "   "})
    assert "Invalid input: name:" in text
    assert "Name must not be empty." in text
    assert _site_count(db) == 0


# --- 401: same codes and shape as the REST API -------------------------------------


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("initialize", INIT_PARAMS),
        ("tools/list", None),
        ("tools/call", LIST_SITES),
        ("tools/call", LIST_CLASSES),
        ("tools/call", CREATE_SITE),
    ],
)
def test_no_token_is_401(client, admin_user, method, params):
    _assert_401(_post(client, method, params), "NOT_AUTHENTICATED")


@pytest.mark.parametrize(
    "authorization", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer ", "Token abc", "bearer"]
)
def test_malformed_authorization_header_is_401(client, admin_user, authorization):
    r = _post(client, "tools/list", headers={**AFTER_INIT, "Authorization": authorization})
    _assert_401(r, "NOT_AUTHENTICATED")


def test_garbage_token_is_401(client, admin_user):
    r = _post(client, "tools/list", headers={**AFTER_INIT, **_bearer("not-a-jwt")})
    _assert_401(r, "INVALID_TOKEN")


def test_token_signed_with_another_secret_is_401(client, admin_user):
    forged = jwt.encode(
        {
            "sub": str(admin_user.id),
            "type": security.ACCESS_TOKEN_TYPE,
            "iss": security.JWT_ISSUER,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        "some-other-secret-" + "y" * 40,
        algorithm=security.JWT_ALGORITHM,
    )
    r = _post(client, "tools/list", headers={**AFTER_INIT, **_bearer(forged)})
    _assert_401(r, "INVALID_TOKEN")


def test_expired_token_is_401(client, admin_user):
    old = security.create_access_token(admin_user.id, now=datetime.now(UTC) - timedelta(days=1))
    r = _post(client, "tools/list", headers={**AFTER_INIT, **_bearer(old)})
    _assert_401(r, "TOKEN_EXPIRED")


def test_refresh_token_used_as_access_token_is_401(client, tokens):
    r = _post(client, "tools/list", headers={**AFTER_INIT, **_bearer(tokens["refreshToken"])})
    _assert_401(r, "INVALID_TOKEN")


def test_inactive_user_is_401(client, admin_user, db):
    user = _make_user(db, "gone@example.com", active=False)
    r = _post(
        client,
        "tools/call",
        LIST_SITES,
        headers={**AFTER_INIT, **_bearer(security.create_access_token(user.id))},
    )
    _assert_401(r, "INVALID_TOKEN")


def test_rest_api_is_not_affected(client, auth_headers):
    # The middleware wraps only /mcp: REST routes keep their own auth.
    assert client.get("/api/v1/auth/me", headers=auth_headers).status_code == 200
    assert client.get("/health").status_code == 200


def test_cors_preflight_is_not_blocked_by_auth(client):
    # Browsers send preflights without Authorization; CORSMiddleware answers them.
    r = client.options(
        MCP,
        headers={
            "Origin": "http://localhost:5500",  # CORS_ORIGINS in tests/conftest.py
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert r.status_code == 200, r.text
    assert r.headers["access-control-allow-origin"] == "http://localhost:5500"
