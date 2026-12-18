"""Postman contract tests for Pallab's endpoints + the 5-question test sheet (S6).

1. The shared collection has the S6 requests in "Shadman - tests", appended after the
   existing ones, wired the right way: authenticated requests inherit the collection Bearer
   token, "- No Token" requests use `noauth`, negative bodies/queries are the bad input the test
   expects, and the seeded site ids are looked up from `GET /api/v1/sites`.
2. The key lists and values the Postman scripts check match the **shipped** schemas and data
   (the code wins over the plan's contract table).
3. The "not shipped yet" soft-skip works: a missing route answers 404 `NOT_FOUND`, an unknown
   site on a shipped route answers 404 `SITE_NOT_FOUND`, so the two cannot be confused.
4. `docs/postman/TEST_SHEET.md` has exactly 5 questions with expected facts and failures, and
   no secrets.

Like a Go test that loads a fixture file and checks it against the real structs.
"""

import json
import re

import pytest

from app.api.routers import chat as chat_router
from app.schemas.resource import DEMO_DISCLAIMER, ReferenceSiteOut, SiteResourceOut
from app.services import resource_service, site_service
from tests.test_mcp_inspector import (
    BEARER_VALUE_RE,
    COLLECTION,
    ENVIRONMENT,
    JWT_RE,
    LONG_HEX_RE,
    POSTMAN_DIR,
    needs_docs,
)

FOLDER = "Shadman - tests"
SHEET = POSTMAN_DIR / "TEST_SHEET.md"
UNKNOWN = "00000000-0000-0000-0000-000000000000"
NEW_ENV = ("coxBazarSiteId", "sirajganjSiteId")

PRE_S6 = [
    "Get Current User - No Token",
    "Get Site - Unknown Id",
    "Create Site - Invalid Body",
    "MCP - Initialize",
    "MCP - Initialize - No Token",
    "MCP - List Tools",
    "MCP - Call list_sites",
    "MCP - Call list_turbine_classes",
    "MCP - Call create_site",
    "MCP - Call create_site - Invalid",
    "MCP - Initialize - Latest Protocol",
    "MCP - Notifications Initialized",
    "MCP - Smoke - Antigravity Prompt Tools",
]
S6 = [
    "Seeded Sites - Find Ids",
    "Reference Sites - Shipped Shape",
    "Reference Sites - No Token",
    "Reference Sites - Invalid State",
    "Site Resource - Cox's Bazar",
    "Site Resource - No Token",
    "Site Resource - Unknown Id",
    "Site Resource - Invalid Id",
    "Site Yield - Cox's Bazar",
    "Site Yield - No Token",
    "Site Yield - Unknown Id",
    "Site Yield - Invalid Id",
    "Site Yield ML - Cox's Bazar",
    "Site Yield ML - Sirajganj",
    "Site Yield ML - No Token",
    "Site Yield ML - Unknown Id",
    "Site Yield ML - Invalid Id",
    "Site Summary - English",
    "Site Summary - Bangla",
    "Site Summary - Invalid Language",
    "Site Summary - No Token",
    "Site Summary - Unknown Id",
    "Docs Search",
    "Docs Search - Empty Query",
    "Docs Search - No Token",
    "Chat - Reply Or Not Configured",
    "Chat Stream - SSE",
    "Chat - No Token",
    "Chat - Empty Messages",
    "Chat - Site-Aware Cox's Bazar",
]
# Endpoints not on main yet (P3 on an unmerged branch; P4/P6/P7 not built): soft-skipped.
NOT_MERGED = ("Site Yield", "Site Summary", "Docs Search")
BAD_INPUT = ("- Invalid Id", "- Invalid State", "- Invalid Language", "- Empty Query")


def _folder() -> list[dict]:
    collection = json.loads(COLLECTION.read_text(encoding="utf-8"))
    assert collection["item"][-1]["name"] == FOLDER  # Shadman's folder runs last
    return collection["item"][-1]["item"]


def _requests() -> dict[str, dict]:
    return {r["name"]: r for r in _folder()}


def _script(req: dict, listen: str = "test") -> str:
    event = next((e for e in req["event"] if e["listen"] == listen), None)
    return "" if event is None else "\n".join(event["script"]["exec"])


def _quoted(js: str) -> list[str]:
    return re.findall(r"'([a-z_]+)'", js)


# --- 1. the collection -------------------------------------------------------------------


@needs_docs
def test_s6_requests_appended_after_the_existing_ones():
    names = [r["name"] for r in _folder()]
    assert names[: len(PRE_S6)] == PRE_S6  # nothing reordered or removed
    # Later steps append after the S6 block (S7: tests/test_mcp_site_resource.py).
    assert names[len(PRE_S6) : len(PRE_S6) + len(S6)] == S6


@needs_docs
def test_s6_auth_inherits_bearer_or_is_noauth():
    collection = json.loads(COLLECTION.read_text(encoding="utf-8"))
    assert collection["auth"]["bearer"][0]["value"] == "{{accessToken}}"
    reqs = _requests()
    for name in S6:
        request = reqs[name]["request"]
        if name.endswith("- No Token"):
            assert request["auth"] == {"type": "noauth"}, name
        else:
            assert "auth" not in request, name  # inherits the collection Bearer token
        assert request["url"]["raw"].startswith("{{baseUrl}}/api/v1/"), name
        assert request["description"], name


@needs_docs
def test_s6_every_request_has_status_and_field_checks():
    reqs = _requests()
    for name in S6:
        js = _script(reqs[name])
        assert "pm.test(" in js, name
        assert "to.have.status(" in js or "to.be.oneOf([200, 503])" in js, name
        assert "pm.expect(" in js, name


@needs_docs
def test_s6_negative_requests_send_the_bad_input():
    reqs = _requests()

    def body(name):
        return json.loads(reqs[name]["request"]["body"]["raw"])

    def query(name):
        return {q["key"]: q["value"] for q in reqs[name]["request"]["url"].get("query", [])}

    assert body("Site Summary - Invalid Language") == {"language": "fr"}
    assert body("Site Summary - English") == {"language": "en"}
    assert body("Site Summary - Bangla") == {"language": "bn"}
    assert body("Chat - Empty Messages") == {"messages": []}
    assert query("Docs Search - Empty Query") == {"q": ""}
    assert query("Reference Sites - Invalid State") == {"state": "X"}
    for name in S6:
        url = reqs[name]["request"]["url"]["raw"]
        if name.endswith("- Unknown Id"):
            assert UNKNOWN in url, name
            assert "SITE_NOT_FOUND" in _script(reqs[name]), name
        if name.endswith("- Invalid Id"):
            assert "/not-a-uuid/" in url, name
        if name.endswith(BAD_INPUT):
            assert "VALIDATION_ERROR" in _script(reqs[name]), name
        if name.endswith("- No Token"):
            assert "NOT_AUTHENTICATED" in _script(reqs[name]), name
        if reqs[name]["request"]["method"] == "POST":
            assert {"key": "Content-Type", "value": "application/json"} in reqs[name]["request"][
                "header"
            ], name


@needs_docs
def test_s6_unmerged_endpoints_soft_skip_on_generic_404():
    reqs = _requests()
    for name in S6:
        js = _script(reqs[name])
        if name.startswith(NOT_MERGED):
            assert "err.code === 'NOT_FOUND'" in js, name
            assert "SKIPPED" in js, name
        else:
            assert "SKIPPED" not in js, name  # shipped endpoints are always checked strictly


@needs_docs
def test_s6_seeded_site_ids_are_looked_up_explicitly():
    reqs = _requests()
    finder = _script(reqs["Seeded Sites - Find Ids"])
    assert reqs["Seeded Sites - Find Ids"]["request"]["url"]["raw"] == "{{baseUrl}}/api/v1/sites"
    # The names the scripts look for are the ones seed-sites gives the sites.
    assert site_service.BD_SITE_NAMES["cox_bazar"] == "Cox's Bazar"
    assert site_service.BD_SITE_NAMES["sirajganj"] == "Sirajganj"
    for var in NEW_ENV:
        assert f"'{var}'" in finder
    for name in S6:
        url = reqs[name]["request"]["url"]["raw"]
        used = [v for v in NEW_ENV if "{{" + v + "}}" in url]
        if not used:
            continue
        pre = _script(reqs[name], "prerequest")
        assert "pm.sendRequest(" in pre and "/api/v1/sites" in pre, name
        assert "Cox's Bazar" in pre and "'Sirajganj'" in pre, name
        assert "pm.environment.get('accessToken')" in pre, name
        for var in used:
            assert f"pm.environment.get('{var}')" in _script(reqs[name]), name  # "is set" check


@needs_docs
def test_s6_environment_variables_are_empty_and_no_secrets():
    env = json.loads(ENVIRONMENT.read_text(encoding="utf-8"))
    values = {v["key"]: v for v in env["values"]}
    for var in NEW_ENV:
        assert values[var]["value"] == "", var
        assert values[var]["enabled"] is True
    assert values["accessToken"]["value"] == ""
    keys = list(values)
    start = keys.index(NEW_ENV[0])
    # appended together, nothing reordered (later steps may append after them)
    assert keys[start : start + len(NEW_ENV)] == list(NEW_ENV)
    for path in (COLLECTION, ENVIRONMENT):
        raw = path.read_text(encoding="utf-8")
        assert JWT_RE.search(raw) is None, path.name
        assert BEARER_VALUE_RE.search(raw) is None, path.name
        assert raw.endswith("}\n") and "\r" not in raw, path.name


# --- 2. the scripts match the shipped code -------------------------------------------------


@needs_docs
def test_reference_sites_script_matches_shipped_schema_and_data():
    js = _script(_requests()["Reference Sites - Shipped Shape"])
    keys = _quoted(re.search(r"const keys = \[(.*?)\];", js).group(1))
    assert keys == list(ReferenceSiteOut.model_fields)
    assert f"'{DEMO_DISCLAIMER}'" in js
    sites = resource_service.list_reference_sites()
    assert len(sites) == 40 and "count).to.eql(40)" in js
    assert sum(s.is_labelled for s in sites) == 30 and "lengthOf(30)" in js
    bd = [s for s in sites if s.state == "BD"]
    assert len(bd) == 10 and not any(s.is_labelled for s in bd)
    cox = next(s for s in sites if s.code == "cox_bazar")
    assert cox.mean_ws_ms == pytest.approx(4.31, abs=0.01)
    assert cox.weibull_k == pytest.approx(2.15, abs=0.01)


@needs_docs
def test_resource_script_matches_shipped_schema():
    js = _script(_requests()["Site Resource - Cox's Bazar"])
    keys = _quoted(re.search(r"pm\.expect\(b\)\.to\.have\.all\.keys\((.*?)\);", js).group(1))
    assert keys == list(SiteResourceOut.model_fields)
    assert "closeTo(4.31, 0.01)" in js and "closeTo(2.15, 0.01)" in js
    assert f"'{DEMO_DISCLAIMER}'" in js


def test_seeded_sites_flow_the_postman_requests_rely_on(client, db, admin_user, auth_headers):
    site_service.seed_bd_sites(db, admin_user)
    sites = client.get("/api/v1/sites", headers=auth_headers).json()
    ids = {s["name"]: s["id"] for s in sites}
    assert {"Cox's Bazar", "Sirajganj"} <= set(ids)

    cox_id = ids["Cox's Bazar"]
    r = client.get(f"/api/v1/sites/{cox_id}/resource", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == set(SiteResourceOut.model_fields)
    assert body["matched_reference"]["code"] == "cox_bazar"
    assert body["matched_reference"]["distance_m"] < 1
    assert body["mean_ws_ms"] == pytest.approx(4.31, abs=0.01)
    assert body["weibull_k"] == pytest.approx(2.15, abs=0.01)
    assert body["disclaimer"] == DEMO_DISCLAIMER

    r = client.get(f"/api/v1/sites/{ids['Sirajganj']}/resource", headers=auth_headers)
    assert r.json()["matched_reference"]["code"] == "sirajganj"


def test_shipped_negative_cases_match_the_postman_expectations(client, auth_headers):
    def code(r):
        return r.status_code, r.json()["error"]["code"]

    assert code(client.get("/api/v1/reference-sites")) == (401, "NOT_AUTHENTICATED")
    r = client.get("/api/v1/reference-sites", params={"state": "X"}, headers=auth_headers)
    assert code(r) == (422, "VALIDATION_ERROR")
    assert "state" in r.json()["error"]["details"]["fields"][0]["field"]
    url = f"/api/v1/sites/{UNKNOWN}/resource"
    assert code(client.get(url)) == (401, "NOT_AUTHENTICATED")
    assert code(client.get(url, headers=auth_headers)) == (404, "SITE_NOT_FOUND")
    r = client.get("/api/v1/sites/not-a-uuid/resource", headers=auth_headers)
    assert code(r) == (422, "VALIDATION_ERROR")

    chat_body = {"messages": [{"role": "user", "content": "hi"}]}
    assert code(client.post("/api/v1/chat", json=chat_body)) == (401, "NOT_AUTHENTICATED")
    r = client.post("/api/v1/chat", json={"messages": []}, headers=auth_headers)
    assert code(r) == (422, "VALIDATION_ERROR")
    chat_router._client.cache_clear()
    chat_router._async_client.cache_clear()
    for path in ("/api/v1/chat", "/api/v1/chat/stream"):  # tests run without GROQ_API_KEY
        r = client.post(path, json=chat_body, headers=auth_headers)
        assert code(r) == (503, "CHAT_UNAVAILABLE"), path


# --- 3. the soft-skip discriminator -----------------------------------------------------------


def test_missing_route_is_generic_not_found_unknown_site_is_site_not_found(client, auth_headers):
    for headers in ({}, auth_headers):  # routing happens before auth
        r = client.get(f"/api/v1/sites/{UNKNOWN}/no-such-route", headers=headers)
        assert (r.status_code, r.json()["error"]["code"]) == (404, "NOT_FOUND")
    r = client.get(f"/api/v1/sites/{UNKNOWN}/resource", headers=auth_headers)
    assert r.json()["error"]["code"] == "SITE_NOT_FOUND"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", f"/api/v1/sites/{UNKNOWN}/yield", None),
        ("GET", f"/api/v1/sites/{UNKNOWN}/yield/ml", None),
        ("POST", f"/api/v1/sites/{UNKNOWN}/summary", {"language": "en"}),
    ],
)
def test_unmerged_site_endpoints_are_either_missing_or_site_not_found(
    client, auth_headers, method, path, body
):
    """Holds before Pallab merges (NOT_FOUND → Postman says SKIPPED) and after (SITE_NOT_FOUND)."""
    r = client.request(method, path, json=body, headers=auth_headers)
    assert r.status_code == 404
    assert r.json()["error"]["code"] in {"NOT_FOUND", "SITE_NOT_FOUND"}


# --- 4. the test sheet ------------------------------------------------------------------------


@needs_docs
def test_test_sheet_has_five_questions_with_facts_and_failures():
    text = SHEET.read_text(encoding="utf-8")
    sections = re.split(r"^### ", text, flags=re.M)[1:]
    assert [s.split(" ", 1)[0] for s in sections] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    for section in sections:
        assert re.search(r"^> \S", section, flags=re.M), section[:20]  # the fixed question
        assert "**Expected facts:**" in section, section[:20]
        assert "**Failure:**" in section, section[:20]
    assert "Inventing a number fails the question" in text
    for fact in ("4.31", "2.15", "3.75", "4.06", "extrapolating", "Hatiya Island", "Bangla"):
        assert fact in text, fact


@needs_docs
def test_test_sheet_has_no_secrets():
    text = SHEET.read_text(encoding="utf-8")
    assert JWT_RE.search(text) is None
    assert LONG_HEX_RE.search(text) is None
    assert BEARER_VALUE_RE.search(text) is None
    for line in text.splitlines():
        m = re.search(r"(?i)(password|token|key)\w*\s*[:=]\s*(\S+)", line)
        assert m is None or m.group(2).startswith(("<", "`", "{{", "$")), line
