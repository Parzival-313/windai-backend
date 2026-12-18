"""MCP tools `estimate_yield`, `search_docs` and `rank_sites` (SB1).

Each tool calls the same service function as its REST twin, so its result must equal the REST
body (plus `status: "ok"`). Errors are MCP tool errors (`isError: true`), like the older tools.
Gemini is never called: the embedder is replaced by a fake, as in tests/test_rag.py.
"""

import json
import re
import uuid

import pytest

from app.core import security
from app.models.doc_chunk import EMBEDDING_DIM, DocChunk
from app.models.user import User
from app.schemas.sites import SiteCreate
from app.services import rag_service, site_service
from tests.test_mcp_inspector import EXPECTED_TOOLS, needs_docs

MCP = "/mcp"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}
COX = "Cox's Bazar"
DISCLAIMER = "demo screening data, not bankable"
NEW_TOOLS = {"estimate_yield", "search_docs", "rank_sites"}


def _rpc(client, auth: dict, method: str, params=None):
    body = {"jsonrpc": "2.0", "id": 7, "method": method}
    if params is not None:
        body["params"] = params
    r = client.post(MCP, json=body, headers={**HEADERS, **auth})
    assert r.status_code == 200, r.text
    data = r.json()
    assert "error" not in data, data
    return data["result"]


def _call(client, auth: dict, tool: str, arguments) -> dict:
    return _rpc(client, auth, "tools/call", {"name": tool, "arguments": arguments})


def _ok(client, auth: dict, tool: str, arguments: dict) -> dict:
    result = _call(client, auth, tool, arguments)
    assert result.get("isError") is not True, result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert result["structuredContent"]["status"] == "ok"
    return result["structuredContent"]


def _error(client, auth: dict, tool: str, arguments) -> str:
    result = _call(client, auth, tool, arguments)
    assert result["isError"] is True, result
    assert not result.get("structuredContent")
    return result["content"][0]["text"]


def _make_user(db, email: str) -> User:
    user = User(email=email, password_hash=security.hash_password("another-good-password"))
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def seeded(db, admin_user) -> dict[str, uuid.UUID]:
    """The admin's 10 seeded Bangladesh sites, by name."""
    return {site.name: site.id for site, _ in site_service.seed_bd_sites(db, admin_user)}


def _basis_vec(axis: int) -> list[float]:
    vec = [0.0] * EMBEDDING_DIM
    vec[axis] = 1.0
    return vec


@pytest.fixture
def doc_chunks(db):
    db.add_all(
        [
            DocChunk(
                source="05_data_notes_and_caveats.md",
                chunk_index=0,
                content="Trap 2: region column is corrupted.",
                embedding=rag_service.normalize_embedding(_basis_vec(0)),
            ),
            DocChunk(
                source="03_physics_yield_methodology.md",
                chunk_index=0,
                content="Physics AEP integrates power curve and Weibull PDF.",
                embedding=rag_service.normalize_embedding(_basis_vec(1)),
            ),
        ]
    )
    db.commit()


@pytest.fixture
def fake_embedder(monkeypatch):
    monkeypatch.setattr(rag_service, "embed_text", lambda _q: _basis_vec(0))


# --- tools/list: 7 tools (SB1), 13 since the site-design tools ----------------------------


def test_server_lists_all_tools(client, auth_headers):
    tools = {t["name"]: t for t in _rpc(client, auth_headers, "tools/list")["tools"]}
    assert len(tools) == 13
    assert set(tools) == EXPECTED_TOOLS
    assert set(tools) >= NEW_TOOLS
    for tool in tools.values():
        assert "ctx" not in tool["inputSchema"].get("properties", {})
        assert "ctx" not in tool["inputSchema"].get("required", [])


def test_new_tools_schemas_and_annotations(client, auth_headers):
    tools = {t["name"]: t for t in _rpc(client, auth_headers, "tools/list")["tools"]}
    for name in NEW_TOOLS:
        tool = tools[name]
        assert tool["title"]
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["openWorldHint"] is False
        assert "Use this when" in tool["description"]
        assert "not bankable" in tool["description"] or name == "search_docs"
        assert "anyOf" not in json.dumps(tool["inputSchema"])
        for prop in tool["inputSchema"]["properties"].values():
            assert prop["description"] or "enum" in prop or prop.get("title")

    est = tools["estimate_yield"]["inputSchema"]
    assert set(est["properties"]) == {"site_id", "site_name"}
    assert not est.get("required")
    assert all(p["default"] == "" for p in est["properties"].values())
    assert "PHYSICS" in tools["estimate_yield"]["description"]
    assert "ML-CORRECTED" in tools["estimate_yield"]["description"]
    assert "extrapolating" in tools["estimate_yield"]["description"]

    docs = tools["search_docs"]["inputSchema"]
    assert set(docs["properties"]) == {"query", "limit"}
    assert docs["required"] == ["query"]
    assert (docs["properties"]["query"]["minLength"], docs["properties"]["query"]["maxLength"]) == (
        1,
        500,
    )
    assert (docs["properties"]["limit"]["minimum"], docs["properties"]["limit"]["maximum"]) == (
        1,
        20,
    )
    assert docs["properties"]["limit"]["default"] == 4

    rank = tools["rank_sites"]["inputSchema"]
    assert set(rank["properties"]) == {"sort_by", "turbine_class_id"}
    assert not rank.get("required")
    assert rank["properties"]["sort_by"]["enum"] == [
        "physics_cf",
        "corrected_cf",
        "mean_ws_ms",
        "physics_aep_mwh",
        "corrected_aep_mwh",
    ]
    assert rank["properties"]["sort_by"]["default"] == "physics_cf"
    assert rank["properties"]["turbine_class_id"]["default"] == "g36"


# --- estimate_yield -------------------------------------------------------------------------


def _rest(client, auth: dict, site_id, suffix: str) -> dict:
    r = client.get(f"/api/v1/sites/{site_id}/{suffix}", headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_estimate_yield_cox_bazar_equals_rest_physics_and_ml(client, auth_headers, seeded):
    sid = seeded[COX]
    out = _ok(client, auth_headers, "estimate_yield", {"site_id": str(sid)})
    assert out["physics"] == _rest(client, auth_headers, sid, "yield")
    assert out["ml"] == _rest(client, auth_headers, sid, "yield/ml")
    assert set(out) == {"status", "physics", "ml", "extrapolating", "disclaimer"}
    # Physics and ML values are both there, and agree on the physics part.
    assert out["physics"]["physics_aep_mwh"] == out["ml"]["physics_aep_mwh"]
    assert out["physics"]["physics_cf"] == out["ml"]["physics_cf"]
    assert out["ml"]["corrected_cf"] != out["ml"]["physics_cf"]
    assert out["extrapolating"] is False and out["ml"]["extrapolating"] is False
    assert out["disclaimer"] == DISCLAIMER
    assert out["physics"]["disclaimer"] == out["ml"]["disclaimer"] == DISCLAIMER
    assert out["ml"]["caveat"]
    assert out["ml"]["matched_reference"]["code"] == "cox_bazar"


def test_estimate_yield_sirajganj_is_extrapolating(client, auth_headers, seeded):
    sid = seeded["Sirajganj"]
    out = _ok(client, auth_headers, "estimate_yield", {"site_name": "Sirajganj"})
    assert out["extrapolating"] is True
    assert out["ml"] == _rest(client, auth_headers, sid, "yield/ml")
    assert out["physics"] == _rest(client, auth_headers, sid, "yield")
    assert out["disclaimer"] == DISCLAIMER


@pytest.mark.parametrize("name", [COX, "cox's bazar", "  COX’S   Bazar  ", "cox_bazar"])
def test_estimate_yield_by_name_or_code(client, auth_headers, seeded, name):
    out = _ok(client, auth_headers, "estimate_yield", {"site_name": name})
    assert out["physics"]["site_id"] == str(seeded[COX])
    assert out["ml"]["site_id"] == str(seeded[COX])


def test_estimate_yield_user_created_site(client, admin_user, auth_headers, db):
    site = site_service.create_site(
        db, admin_user, SiteCreate(name="My Coast", lat=21.5, lon=91.9, radius=1800, count=2)
    )
    out = _ok(client, auth_headers, "estimate_yield", {"site_name": "my coast"})
    assert out["ml"] == _rest(client, auth_headers, site.id, "yield/ml")


def test_estimate_yield_other_users_site_is_tool_error(client, auth_headers, db, seeded):
    other = _make_user(db, "other@example.com")
    theirs = site_service.create_site(
        db, other, SiteCreate(name="Their Site", lat=22.0, lon=91.0, radius=1500, count=2)
    )
    assert "SITE_NOT_FOUND" in _error(
        client, auth_headers, "estimate_yield", {"site_id": str(theirs.id)}
    )
    assert "SITE_NOT_FOUND" in _error(
        client, auth_headers, "estimate_yield", {"site_name": "Their Site"}
    )
    other_auth = {"Authorization": f"Bearer {security.create_access_token(other.id)}"}
    assert "SITE_NOT_FOUND" in _error(
        client, other_auth, "estimate_yield", {"site_id": str(seeded[COX])}
    )


@pytest.mark.parametrize(
    ("arguments", "needle"),
    [
        ({"site_id": str(uuid.uuid4())}, "SITE_NOT_FOUND"),
        ({"site_name": "Atlantis"}, "SITE_NOT_FOUND"),
        ({}, "exactly one of site_id or site_name"),
        ({"site_id": str(uuid.uuid4()), "site_name": COX}, "exactly one of site_id or site_name"),
        ({"site_id": "not-a-uuid"}, "site_id: Input should be a valid UUID (uuid_parsing)"),
        ({"site_id": 12345}, "site_id"),
        ({"site_name": "x" * 101}, "site_name"),
    ],
)
def test_estimate_yield_bad_input_is_tool_error(client, auth_headers, seeded, arguments, needle):
    assert needle in _error(client, auth_headers, "estimate_yield", arguments)


# --- search_docs ----------------------------------------------------------------------------


def _rest_docs(client, auth: dict, **params) -> dict:
    r = client.get("/api/v1/docs/search", params=params, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_search_docs_equals_rest(client, auth_headers, doc_chunks, fake_embedder):
    out = _ok(client, auth_headers, "search_docs", {"query": "region column", "limit": 2})
    rest = _rest_docs(client, auth_headers, q="region column", limit=2)
    assert out == {"status": "ok", **rest}
    assert out["count"] == 2
    assert out["results"][0]["source"] == "05_data_notes_and_caveats.md"
    assert out["results"][0]["score"] == pytest.approx(1.0, abs=1e-5)
    assert out["results"][0]["score"] > out["results"][1]["score"]


def test_search_docs_default_limit_and_query_is_trimmed(
    client, auth_headers, doc_chunks, fake_embedder
):
    out = _ok(client, auth_headers, "search_docs", {"query": "  region column  "})
    assert out["query"] == "region column"
    assert out == {"status": "ok", **_rest_docs(client, auth_headers, q="region column")}
    assert out["count"] == 2  # only 2 chunks exist; the default limit is 4


def test_search_docs_limit_is_respected(client, auth_headers, doc_chunks, fake_embedder):
    out = _ok(client, auth_headers, "search_docs", {"query": "region", "limit": 1})
    assert out["count"] == len(out["results"]) == 1


def test_search_docs_no_chunks_is_ok_and_empty(client, auth_headers, fake_embedder):
    out = _ok(client, auth_headers, "search_docs", {"query": "anything"})
    assert (out["count"], out["results"]) == (0, [])


def test_search_docs_blank_query_is_tool_error(client, auth_headers, fake_embedder):
    text = _error(client, auth_headers, "search_docs", {"query": "   "})
    assert text.endswith("Invalid input: query: Query must not be blank. (value_error)")


@pytest.mark.parametrize(
    ("arguments", "needle"),
    [
        ({"query": ""}, "query"),
        ({}, "query"),
        ({"query": "x" * 501}, "query"),
        ({"query": "ok", "limit": 0}, "limit"),
        ({"query": "ok", "limit": 21}, "limit"),
        ({"query": "ok", "limit": "many"}, "limit"),
        ({"query": ["a"]}, "query"),
    ],
)
def test_search_docs_bad_input_is_tool_error(
    client, auth_headers, fake_embedder, arguments, needle
):
    assert needle in _error(client, auth_headers, "search_docs", arguments)


def test_search_docs_not_configured_is_generic_tool_error(client, auth_headers, doc_chunks):
    # GEMINI_API_KEY is empty in tests: REST answers 503 RAG_UNAVAILABLE with a message about
    # the missing key; the tool answers with a generic error that names no provider.
    r = client.get("/api/v1/docs/search", params={"q": "traps"}, headers=auth_headers)
    assert r.status_code == 503 and r.json()["error"]["code"] == "RAG_UNAVAILABLE"
    text = _error(client, auth_headers, "search_docs", {"query": "traps"})
    assert text == (
        "Error executing tool search_docs: RAG_UNAVAILABLE: Documentation search is not "
        "available right now. Try again later."
    )


@pytest.mark.parametrize(
    "message",
    [
        "Gemini embeddings error 429.",
        "Could not reach Gemini embeddings API: ConnectError('https://generativelanguage"
        ".googleapis.com/v1beta/models/x:embedContent')",
        "Gemini embeddings returned invalid JSON.",
    ],
)
def test_search_docs_provider_failures_hide_provider_details(
    client, auth_headers, doc_chunks, monkeypatch, message
):
    def boom(_query):
        raise rag_service.RagUnavailableError(message, status_code=503)

    monkeypatch.setattr(rag_service, "embed_text", boom)
    text = _error(client, auth_headers, "search_docs", {"query": "traps"})
    assert text.startswith("Error executing tool search_docs: RAG_UNAVAILABLE: ")
    for leak in ("Gemini", "429", "googleapis", "http", "Traceback", "Connect", "JSON"):
        assert leak not in text, leak
    assert "api_key" not in text.lower() and "GEMINI" not in text


# --- rank_sites -----------------------------------------------------------------------------


def _rest_rank(client, auth: dict, **params) -> dict:
    r = client.get("/api/v1/reference-sites/rank", params=params, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_rank_sites_default_equals_rest(client, auth_headers):
    out = _ok(client, auth_headers, "rank_sites", {})
    assert out == {"status": "ok", **_rest_rank(client, auth_headers)}
    assert (out["count"], out["sort_by"], out["turbine_class_id"]) == (10, "physics_cf", "g36")
    assert out["disclaimer"] == DISCLAIMER
    assert out["caveat"]
    # Physics and ML values side by side for every site.
    for site in out["sites"]:
        for key in ("physics_cf", "physics_aep_mwh", "corrected_cf", "corrected_aep_mwh"):
            assert isinstance(site[key], float), key
        assert set(site["range_cf"]) == {"low", "high"}
        assert isinstance(site["extrapolating"], bool)
    last = out["sites"][-1]
    assert (last["code"], last["extrapolating"]) == ("sirajganj", True)


@pytest.mark.parametrize(
    ("arguments", "rest_params"),
    [
        ({"sort_by": "corrected_cf"}, {"sort_by": "corrected_cf"}),
        ({"sort_by": "mean_ws_ms"}, {"sort_by": "mean_ws_ms"}),
        (
            {"sort_by": "corrected_aep_mwh", "turbine_class_id": "g45"},
            {"sort_by": "corrected_aep_mwh", "turbine_class_id": "g45"},
        ),
    ],
)
def test_rank_sites_other_metrics_equal_rest(client, auth_headers, arguments, rest_params):
    out = _ok(client, auth_headers, "rank_sites", arguments)
    assert out == {"status": "ok", **_rest_rank(client, auth_headers, **rest_params)}
    assert out["sort_by"] == arguments["sort_by"]


def test_rank_sites_windiest_is_hatiya(client, auth_headers):
    out = _ok(client, auth_headers, "rank_sites", {"sort_by": "mean_ws_ms"})
    assert out["sites"][0]["name"] == "Hatiya Island"
    assert out["sites"][-1]["name"] == "Sirajganj"


def test_rank_sites_does_not_need_saved_sites(client, auth_headers, admin_user):
    # It ranks the 10 reference sites, not the user's own: works with no saved sites.
    assert _ok(client, auth_headers, "rank_sites", {})["count"] == 10


@pytest.mark.parametrize(
    ("arguments", "needle"),
    [
        ({"turbine_class_id": "g99"}, "TURBINE_CLASS_NOT_FOUND"),
        ({"sort_by": "best"}, "sort_by"),
        ({"sort_by": 5}, "sort_by"),
        ({"turbine_class_id": ""}, "turbine_class_id"),
        ({"turbine_class_id": "x" * 33}, "turbine_class_id"),
    ],
)
def test_rank_sites_bad_input_is_tool_error(client, auth_headers, arguments, needle):
    assert needle in _error(client, auth_headers, "rank_sites", arguments)


# --- 401 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(NEW_TOOLS))
@pytest.mark.parametrize("authorization", [None, "Bearer not-a-jwt"])
def test_new_tools_without_valid_token_are_401(client, admin_user, tool, authorization):
    headers = dict(HEADERS)
    if authorization:
        headers["Authorization"] = authorization
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": {"query": "x", "site_name": COX}},
    }
    r = client.post(MCP, json=body, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    expected = "NOT_AUTHENTICATED" if authorization is None else "INVALID_TOKEN"
    assert r.json()["error"]["code"] == expected


# --- Postman (shared collection, "Shadman - tests") -----------------------------------------

SB1_REQUESTS = {
    # name: (JSON-RPC id, tool, arguments)
    "MCP - List Tools - 13 Tools": (29, None, None),
    "MCP - Call estimate_yield - Cox's Bazar": (
        30,
        "estimate_yield",
        {"site_id": "{{coxBazarSiteId}}"},
    ),
    "MCP - Call estimate_yield - Sirajganj Extrapolating": (
        31,
        "estimate_yield",
        {"site_name": "Sirajganj"},
    ),
    "MCP - Call estimate_yield - Unknown Name": (32, "estimate_yield", {"site_name": "Atlantis"}),
    "MCP - Call estimate_yield - No Token": (33, "estimate_yield", {"site_name": "cox_bazar"}),
    "MCP - Call search_docs": (34, "search_docs", {"query": "capacity factor", "limit": 2}),
    "MCP - Call search_docs - Empty Query": (35, "search_docs", {"query": "   "}),
    "MCP - Call search_docs - No Token": (36, "search_docs", {"query": "ML correction"}),
    "MCP - Call rank_sites": (37, "rank_sites", {}),
    "MCP - Call rank_sites - By Mean Wind Speed": (
        38,
        "rank_sites",
        {"sort_by": "mean_ws_ms", "turbine_class_id": "g36"},
    ),
    "MCP - Call rank_sites - Unknown Class": (
        39,
        "rank_sites",
        {"turbine_class_id": "g99"},
    ),
    "MCP - Call rank_sites - Bad Metric": (40, "rank_sites", {"sort_by": "best"}),
    "MCP - Call rank_sites - No Token": (41, "rank_sites", {}),
}


def _shadman_folder() -> list[dict]:
    from tests.test_mcp_inspector import COLLECTION

    collection = json.loads(COLLECTION.read_text(encoding="utf-8"))
    assert collection["item"][-1]["name"] == "Shadman - tests"
    return collection["item"][-1]["item"]


def _js(req: dict, listen: str) -> str:
    return "\n".join(next(e for e in req["event"] if e["listen"] == listen)["script"]["exec"])


@needs_docs
def test_postman_sb1_requests_appended_last_and_wired():
    from tests.test_mcp_site_resource import S7_REQUESTS

    folder = _shadman_folder()
    names = [r["name"] for r in folder]
    assert names[-len(SB1_REQUESTS) :] == list(SB1_REQUESTS)
    # The S7 block sits directly before the SB1 block: nothing was reordered or removed.
    before = names[: -len(SB1_REQUESTS)]
    assert before[-len(S7_REQUESTS) :] == list(S7_REQUESTS)
    assert len(before) == 51 and len(names) == 51 + len(SB1_REQUESTS)
    reqs = {r["name"]: r for r in folder}
    headers = reqs["MCP - List Tools"]["request"]["header"]
    for name, (rid, tool, arguments) in SB1_REQUESTS.items():
        req = reqs[name]
        assert req["request"]["url"]["raw"] == "{{baseUrl}}/mcp"
        assert req["request"]["header"] == headers
        body = json.loads(req["request"]["body"]["raw"])
        if tool is None:
            assert body == {"jsonrpc": "2.0", "id": rid, "method": "tools/list"}
        else:
            assert body == {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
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
def test_postman_sb1_success_scripts_compare_with_rest():
    reqs = {r["name"]: r for r in _shadman_folder()}
    for name, rest_path in (
        ("MCP - Call estimate_yield - Cox's Bazar", "/yield/ml"),
        ("MCP - Call estimate_yield - Sirajganj Extrapolating", "/yield/ml"),
        ("MCP - Call search_docs", "/api/v1/docs/search"),
        ("MCP - Call rank_sites", "/api/v1/reference-sites/rank"),
        ("MCP - Call rank_sites - By Mean Wind Speed", "/api/v1/reference-sites/rank"),
    ):
        js = _js(reqs[name], "test")
        assert rest_path in js and "pm.sendRequest(" in js, name
        if name != "MCP - Call search_docs":  # the docs-search result has no disclaimer field
            assert "demo screening data, not bankable" in js, name
        assert "to.eql(" in js, name
    for name in (
        "MCP - Call estimate_yield - Cox's Bazar",
        "MCP - Call estimate_yield - Sirajganj Extrapolating",
    ):
        js = _js(reqs[name], "test")
        assert "'/yield'" in js and "'physics'" in js and "'ml'" in js, name
    cox = _js(reqs["MCP - Call estimate_yield - Cox's Bazar"], "test")
    assert "extrapolating).to.eql(false)" in cox
    assert "extrapolating).to.eql(true)" in _js(
        reqs["MCP - Call estimate_yield - Sirajganj Extrapolating"], "test"
    )


@needs_docs
def test_postman_sb1_tool_list_request_expects_all_tools():
    # was 7 tools (SB1); 13 since the site-design tools (2026-12-18)
    reqs = {r["name"]: r for r in _shadman_folder()}
    js = _js(reqs["MCP - List Tools - 13 Tools"], "test")
    assert f"lengthOf({len(EXPECTED_TOOLS)})" in js
    for name in EXPECTED_TOOLS:
        assert f"'{name}'" in js, name


@needs_docs
def test_postman_sb1_error_texts_match_the_server(client, auth_headers, seeded):
    """Each needle the Postman error requests look for is in the real tool-error text."""
    reqs = {r["name"]: r for r in _shadman_folder()}
    for name, (_, tool, arguments) in SB1_REQUESTS.items():
        if not any(k in name for k in ("Unknown", "Empty", "Bad Metric")):
            continue
        arguments = json.loads(json.dumps(arguments))
        text = _error(client, auth_headers, tool, arguments)
        needles = re.findall(r"to\.include\((\".*?\")\);", _js(reqs[name], "test"))
        assert needles, name
        for needle in needles:
            assert json.loads(needle) in text, (name, needle, text)
