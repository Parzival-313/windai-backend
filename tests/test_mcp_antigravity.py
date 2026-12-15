"""Antigravity connection guide + generic remote-client sequence (S5b).

1. `docs/MCP_CONNECT_ANTIGRAVITY.md` holds no secrets, and its JSON config block parses with
   the keys Antigravity's docs name (`mcpServers` → `serverUrl` + `headers`) and the
   `<ACCESS_TOKEN>` placeholder.
2. The request sequence every remote Streamable HTTP client sends (initialize →
   notifications/initialized → tools/list → tools/call list_sites) works for each handshake
   version. Antigravity's own protocol version is not documented, so all are tested.
3. The Postman request "MCP - Smoke - Antigravity Prompt Tools" exists and is wired like
   "MCP - List Tools".
"""

import json
import re

import pytest

from app.services import site_service
from tests.test_mcp_inspector import (
    BASE_HEADERS,
    BEARER_VALUE_RE,
    COLLECTION,
    EXPECTED_TOOLS,
    HANDSHAKE_VERSIONS,
    JWT_RE,
    LONG_HEX_RE,
    MCP,
    ROOT,
)

GUIDE = ROOT / "docs" / "MCP_CONNECT_ANTIGRAVITY.md"
needs_guide = pytest.mark.skipif(not GUIDE.is_file(), reason="docs not mounted in container")
SMOKE_REQUEST = "MCP - Smoke - Antigravity Prompt Tools"


def _guide() -> str:
    return GUIDE.read_text(encoding="utf-8")


def _json_blocks(text: str) -> list[dict]:
    return [json.loads(b) for b in re.findall(r"```json\n(.*?)\n```", text, flags=re.S)]


# --- the guide --------------------------------------------------------------------


@needs_guide
def test_guide_has_no_secrets():
    text = _guide()
    assert JWT_RE.search(text) is None
    assert LONG_HEX_RE.search(text) is None
    assert BEARER_VALUE_RE.search(text) is None, "a real-looking bearer token"
    for line in text.splitlines():
        # "password: x" / "password = x" only with a placeholder, code name or a variable.
        m = re.search(r"(?i)password\w*\s*[:=]\s*(\S+)", line)
        assert m is None or m.group(1).startswith(("<", "`", "{{", "$")), line


@needs_guide
def test_guide_config_block_parses_with_placeholder():
    blocks = _json_blocks(_guide())
    assert len(blocks) == 1
    servers = blocks[0]["mcpServers"]
    assert list(servers) == ["aeolus-local"]
    entry = servers["aeolus-local"]
    assert entry["serverUrl"] == "http://localhost:8000/mcp"
    assert entry["headers"] == {"Authorization": "Bearer <ACCESS_TOKEN>"}
    # Antigravity does not support the legacy SSE fields; AEOLUS has no OAuth.
    for unsupported in ("httpUrl", "sseUrl", "oauth", "authProviderType", "type"):
        assert unsupported not in entry


@needs_guide
def test_guide_covers_the_step():
    text = _guide()
    for needed in (
        *EXPECTED_TOOLS,
        "get_site_resource",
        "estimate_yield",
        "search_docs",
        "rank_sites",
        "http://localhost:8000/mcp",
        "https://<RENDER_SERVICE>.onrender.com/mcp",
        "/api/v1/auth/login",
        "30 minutes",
        "refresh token",
        "~/.gemini/config/mcp_config.json",
        ".agents/mcp_config.json",
        "https://antigravity.google/docs/mcp",
        "list the sites",
        "show the resource for cox_bazar",
        "estimate the yield for cox_bazar",
        "No such tool yet",
        "NOT_AUTHENTICATED",
        "INVALID_TOKEN",
        "TOKEN_EXPIRED",
        "WWW-Authenticate: Bearer",
        "/health",
        "Task group is not initialized",
        "not confirmed",
        "Never commit",
    ):
        assert needed in text, needed


# --- the generic remote-client sequence -------------------------------------------


@pytest.mark.parametrize("version", HANDSHAKE_VERSIONS)
def test_remote_client_sequence(client, auth_headers, admin_user, db, version):
    site_service.seed_bd_sites(db, admin_user)  # gives the admin a "Cox's Bazar" site
    after_init = {**BASE_HEADERS, **auth_headers, "MCP-Protocol-Version": version}

    def rpc(method, params=None, rid=1, headers=after_init):
        body = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        r = client.post(MCP, json=body, headers=headers)
        assert r.status_code == 200, r.text
        assert "mcp-session-id" not in r.headers
        data = r.json()
        assert data["id"] == rid and "error" not in data, data
        return data["result"]

    init = rpc(
        "initialize",
        {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "generic-remote-client", "version": "1.0"},
        },
        rid=0,
        headers={**BASE_HEADERS, **auth_headers},
    )
    assert init["protocolVersion"] == version
    assert "tools" in init["capabilities"]

    r = client.post(
        MCP, json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=after_init
    )
    assert r.status_code == 202 and r.content == b""

    tools = {t["name"] for t in rpc("tools/list")["tools"]}
    assert tools == EXPECTED_TOOLS  # estimate_yield is added once P3/P4 are merged

    result = rpc("tools/call", {"name": "list_sites", "arguments": {}}, rid=2)
    assert result.get("isError") is not True
    sites = result["structuredContent"]
    assert sites["status"] == "ok"
    assert sites["count"] == len(sites["sites"]) == 10
    assert "Cox's Bazar" in {s["name"] for s in sites["sites"]}


def test_header_from_config_block_is_accepted_and_placeholder_is_not(client, tokens):
    # What Antigravity sends from `headers`: the placeholder left in by mistake → 401.
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}
    r = client.post(
        MCP, json=init, headers={**BASE_HEADERS, "Authorization": "Bearer <ACCESS_TOKEN>"}
    )
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["error"]["code"] == "INVALID_TOKEN"
    # The refresh token is not a Bearer token either.
    refresh = {**BASE_HEADERS, "Authorization": f"Bearer {tokens['refreshToken']}"}
    assert client.post(MCP, json=init, headers=refresh).json()["error"]["code"] == "INVALID_TOKEN"


# --- Postman ----------------------------------------------------------------------


@needs_guide
def test_postman_has_the_antigravity_smoke_request():
    collection = json.loads(COLLECTION.read_text(encoding="utf-8"))
    folder = next(f for f in collection["item"] if f["name"] == "Shadman - tests")
    requests = {r["name"]: r for r in folder["item"]}
    smoke = requests[SMOKE_REQUEST]
    names = [r["name"] for r in folder["item"]]
    # Appended after the other MCP requests; the S6 block follows it (no MCP request), and
    # the S7 MCP requests come after the S6 block (last S6 request: the site-aware chat).
    smoke_at = names.index(SMOKE_REQUEST)
    s6_end = names.index("Chat - Site-Aware Cox's Bazar")
    assert names[smoke_at - 1] == "MCP - Notifications Initialized"
    assert not any(n.startswith("MCP - ") for n in names[smoke_at + 1 : s6_end + 1])
    # SB1 requests are appended after the 8 S7 requests (tests/test_mcp_yield_docs_rank.py).
    assert all(n.startswith("MCP - Call get_site_resource") for n in names[s6_end + 1 : s6_end + 9])
    assert json.loads(smoke["request"]["body"]["raw"])["method"] == "tools/list"
    assert "auth" not in smoke["request"]  # inherits the collection Bearer token
    assert smoke["request"]["header"] == requests["MCP - List Tools"]["request"]["header"]
    assert smoke["request"]["url"]["raw"] == "{{baseUrl}}/mcp"
    test_script = "\n".join(
        next(e for e in smoke["event"] if e["listen"] == "test")["script"]["exec"]
    )
    for name in ("list_sites", "get_site_resource", "estimate_yield"):
        assert name in test_script
    # S7: get_site_resource is required (a failing check), estimate_yield is still soft.
    assert "const t = byName.get_site_resource;" in test_script
    assert "not shipped yet (needs P3 + P4 merged)" in test_script
