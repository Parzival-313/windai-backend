"""MCP Inspector compatibility (S5).

1. Replays the HTTP sequence MCP Inspector 2.18.0 sends in its default "Legacy" protocol era
   (initialize with 2025-11-25 → notifications/initialized → tools/list → tools/call), in the
   server's stateless JSON mode, the same way the Inspector's Node backend does.
2. Keeps the Inspector guide and the shared Postman files free of secrets.

Like a Go integration test that drives the router with httptest: raw JSON-RPC over HTTP.
"""

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models.site import Site

MCP = "/mcp"
INSPECTOR_PROTOCOL = "2025-11-25"  # Inspector "Legacy" era (its default)
HANDSHAKE_VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]
BASE_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
AFTER_INIT = {**BASE_HEADERS, "MCP-Protocol-Version": INSPECTOR_PROTOCOL}
EXPECTED_TOOLS = {
    "list_sites",
    "list_turbine_classes",
    "create_site",
    "get_site_resource",
    "estimate_yield",
    "search_docs",
    "rank_sites",
    # AI site design (tests/test_mcp_site_design.py)
    "suggest_site_locations",
    "check_location",
    "suggest_site_changes",
    "create_best_site",
    "create_site_variant",
    "merge_sites",
    "propose_delete_site",
}

ROOT = Path(__file__).resolve().parents[1]
POSTMAN_DIR = ROOT / "docs" / "postman"
GUIDE = POSTMAN_DIR / "MCP_INSPECTOR_GUIDE.md"
COLLECTION = POSTMAN_DIR / "postman_collection.json"
ENVIRONMENT = POSTMAN_DIR / "postman_env.json"

# docs/ is excluded from the Docker image (.dockerignore) but bind-mounted by docker compose.
needs_docs = pytest.mark.skipif(
    not POSTMAN_DIR.is_dir(), reason="docs/postman not mounted in this container"
)

# A JWT is three base64url parts; ours (and every HS256 JWT) start with "eyJ" ('{"').
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
LONG_HEX_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")  # e.g. a pasted Inspector API token
BEARER_VALUE_RE = re.compile(r"Bearer\s+([A-Za-z0-9._~+/=-]{20,})")


def _rpc(client, auth, method, params=None, *, rid=1, headers=AFTER_INIT):
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    r = client.post(MCP, json=body, headers={**headers, **auth})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in r.headers  # stateless
    data = r.json()
    assert data["jsonrpc"] == "2.0"
    assert data["id"] == rid
    assert "error" not in data, data
    return data["result"]


def _initialize(client, auth, version=INSPECTOR_PROTOCOL):
    params = {
        "protocolVersion": version,
        "capabilities": {"roots": {"listChanged": True}},
        "clientInfo": {"name": "inspector-client", "version": "2.18.0"},
    }
    return _rpc(client, auth, "initialize", params, rid=0, headers=BASE_HEADERS)


def _call(client, auth, name, arguments, *, rid):
    return _rpc(client, auth, "tools/call", {"name": name, "arguments": arguments}, rid=rid)


def _ok(result):
    assert result.get("isError") is not True, result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert result["structuredContent"]["status"] == "ok"
    return result["structuredContent"]


def _tool_error(result):
    assert result["isError"] is True, result
    assert "structuredContent" not in result or not result["structuredContent"]
    assert result["content"][0]["type"] == "text"
    return result["content"][0]["text"]


def _site_count(db):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(Site))


# --- the Inspector's request sequence ----------------------------------------------


def test_inspector_legacy_sequence(client, auth_headers, db):
    # 1. initialize: no MCP-Protocol-Version header yet; the server echoes 2025-11-25.
    init = _initialize(client, auth_headers)
    assert init["protocolVersion"] == INSPECTOR_PROTOCOL
    assert init["serverInfo"]["name"] == "aeolus"
    assert init["serverInfo"]["title"] == "AEOLUS wind screening"
    assert "tools" in init["capabilities"]
    assert "not bankable" in init["instructions"]

    # 2. notifications/initialized: a notification (no id) → 202 Accepted, empty body.
    r = client.post(
        MCP,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={**AFTER_INIT, **auth_headers},
    )
    assert r.status_code == 202, r.text
    assert r.content == b""

    # 3. tools/list: exactly the expected tools (EXPECTED_TOOLS), no `ctx` in any schema.
    tools = {t["name"]: t for t in _rpc(client, auth_headers, "tools/list", rid=1)["tools"]}
    assert set(tools) == EXPECTED_TOOLS
    for tool in tools.values():
        assert tool["title"] and tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert "ctx" not in tool["inputSchema"].get("properties", {})
        assert "ctx" not in tool["inputSchema"].get("required", [])
    assert tools["list_sites"]["annotations"]["readOnlyHint"] is True
    assert tools["list_turbine_classes"]["annotations"]["readOnlyHint"] is True
    assert tools["create_site"]["annotations"]["readOnlyHint"] is False
    assert sorted(tools["create_site"]["inputSchema"]["required"]) == ["lat", "lon"]

    # 4. tools/call, in the order of the guide's checklist.
    classes = _ok(_call(client, auth_headers, "list_turbine_classes", {}, rid=2))
    assert [c["id"] for c in classes["turbineClasses"]] == ["g36", "g45", "g62"]

    assert _ok(_call(client, auth_headers, "list_sites", {}, rid=3))["count"] == 0

    created = _ok(
        _call(
            client,
            auth_headers,
            "create_site",
            {"lat": 21.5, "lon": 91.9, "name": "Inspector Test Site", "count": 4},
            rid=4,
        )
    )["site"]
    assert created["name"] == "Inspector Test Site"
    assert (created["model"], created["radius"], created["layoutDir"]) == ("g45", 1800, 270)
    assert len(created["turbines"]) == 4

    listed = _ok(_call(client, auth_headers, "list_sites", {}, rid=5))
    assert [s["id"] for s in listed["sites"]] == [created["id"]]

    # Invalid inputs: tool errors (HTTP 200, isError true), nothing created.
    before = _site_count(db)
    text = _tool_error(
        _call(
            client, auth_headers, "create_site", {"lat": 21.5, "lon": 91.9, "model": "g99"}, rid=6
        )
    )
    assert "model: Unknown turbine class 'g99'" in text
    text = _tool_error(_call(client, auth_headers, "create_site", {"lat": 95, "lon": 91.9}, rid=7))
    assert "lat" in text and "less than or equal to 85" in text
    text = _tool_error(_call(client, auth_headers, "create_site", {"lon": 91.9}, rid=8))
    assert "lat" in text and "Field required" in text
    assert _site_count(db) == before


@pytest.mark.parametrize("version", HANDSHAKE_VERSIONS)
def test_initialize_echoes_each_handshake_version(client, auth_headers, version):
    # Inspector "Legacy" sends 2025-11-25; other clients may send older ones.
    assert _initialize(client, auth_headers, version)["protocolVersion"] == version


def test_initialize_unknown_version_negotiates_latest_handshake(client, auth_headers):
    assert _initialize(client, auth_headers, "2099-01-01")["protocolVersion"] == INSPECTOR_PROTOCOL


@pytest.mark.parametrize(
    "authorization, code",
    [
        (None, "NOT_AUTHENTICATED"),
        ("Bearer not-a-token", "INVALID_TOKEN"),
    ],
)
def test_inspector_without_valid_token_gets_401(client, admin_user, authorization, code):
    # The Inspector shows this 401 as an OAuth failure; the body says the real reason.
    headers = {**BASE_HEADERS, **({"Authorization": authorization} if authorization else {})}
    for body in (
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ):
        r = client.post(MCP, json=body, headers=headers)
        assert r.status_code == 401, r.text
        assert r.headers["www-authenticate"] == "Bearer"
        assert r.json()["error"]["code"] == code


# --- no secrets in the guide or the shared Postman files ---------------------------


@needs_docs
def test_inspector_guide_has_no_secrets():
    text = GUIDE.read_text(encoding="utf-8")
    assert JWT_RE.search(text) is None
    assert LONG_HEX_RE.search(text) is None
    assert BEARER_VALUE_RE.search(text) is None, "a real-looking bearer token"
    assert re.search(r"MCP_INSPECTOR_API_TOKEN=(?!<)\S", text) is None
    for line in text.splitlines():
        # "password: x" / "password=x" only with a placeholder or an env-variable name.
        m = re.search(r"(?i)password\w*\s*[:=]\s*(\S+)", line)
        assert m is None or m.group(1).startswith(("<", "`", "{{")), line


@needs_docs
def test_inspector_guide_covers_the_checklist():
    text = GUIDE.read_text(encoding="utf-8")
    assert "<ACCESS_TOKEN>" in text
    assert "http://localhost:8000/mcp" in text
    assert "<RENDER_SERVICE>" in text
    for needed in (
        *EXPECTED_TOOLS,
        "streamable-http",
        "Custom Headers",
        "isError",
        "NOT_AUTHENTICATED",
        "INVALID_TOKEN",
        "TOKEN_EXPIRED",
        "Task group is not initialized",
        INSPECTOR_PROTOCOL,
    ):
        assert needed in text, needed


@needs_docs
def test_postman_files_hold_no_secrets():
    env = json.loads(ENVIRONMENT.read_text(encoding="utf-8"))
    for var in env["values"]:
        if var.get("type") == "secret" or var["key"] in {"accessToken", "refreshToken"}:
            assert var["value"] == "", var["key"]
    for path in (COLLECTION, ENVIRONMENT):
        raw = path.read_text(encoding="utf-8")
        assert JWT_RE.search(raw) is None, path.name
        assert BEARER_VALUE_RE.search(raw) is None, path.name


@needs_docs
def test_postman_has_the_inspector_handshake_requests():
    collection = json.loads(COLLECTION.read_text(encoding="utf-8"))
    folder = next(f for f in collection["item"] if f["name"] == "Shadman - tests")
    requests = {r["name"]: r for r in folder["item"]}
    init = requests["MCP - Initialize - Latest Protocol"]
    assert json.loads(init["request"]["body"]["raw"])["params"]["protocolVersion"] == (
        INSPECTOR_PROTOCOL
    )
    note = requests["MCP - Notifications Initialized"]
    assert json.loads(note["request"]["body"]["raw"]) == {
        "jsonrpc": "2.0",
        "method": "notifications/initialized",
    }
    for req in (init, note):
        assert "auth" not in req["request"]  # inherits the collection Bearer token
        assert req["request"]["url"]["raw"] == "{{baseUrl}}/mcp"
        assert any(e["listen"] == "test" for e in req["event"])
