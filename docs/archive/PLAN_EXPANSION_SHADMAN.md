# PLAN — Shadman, backend expansion (Blueprint v2)

Scope comes from `docs/AEOLUS_BLUEPRINT_V2.md` (section 6 and section 9). Progress lives in
`docs/PROGRESS_EXPANSION_SHADMAN.md`. Older files (`PLAN_SHADMAN.md`, `PROGRESS_SHADMAN.md`,
`PLAN_PALLAB.md`, …) are finished work: read for context, never edit.

Branch for every step: **`feat/shadman-backend`** (one branch, one commit per step).

## Step list (fixed, copied from the master prompt)

| Step | What |
|---|---|
| STEP 0 | Plan files only (this file and the progress file). No code. |
| SB1 | Add 3 MCP tools: `estimate_yield`, `search_docs`, `rank_sites` (blueprint section 6). |

---

## STEP 0 — plan files

- **Goal:** write this plan and the progress checklist after inspecting the real repo.
- **Branch:** `feat/shadman-backend`.
- **Files touched:** `docs/PLAN_EXPANSION_SHADMAN.md`, `docs/PROGRESS_EXPANSION_SHADMAN.md` (new). Nothing else.
- **Checks:** `git status --short` shows only these two new files.
- **Acceptance:** both files exist; open questions listed for Shadman.

## SB1 — 3 MCP tools

- **Goal:** `/mcp` offers 7 tools. The 3 new ones call the **existing** service functions the
  REST endpoints use. No new calculation logic, no new dependency.
- **Branch:** `feat/shadman-backend`.
- **Files likely touched (verified to exist):**
  - `app/mcp_server.py`: 3 new `@mcp.tool(...)` functions, imports, the server `instructions`
    text.
  - `tests/test_mcp_inspector.py`: `EXPECTED_TOOLS` (line 28) from 4 to 7 names. Used by
    `tests/test_mcp_antigravity.py` too.
  - New test file `tests/test_mcp_yield_docs_rank.py` (name **unverified**, my proposal),
    following `tests/test_mcp_site_resource.py`.
  - `docs/postman/postman_collection.json`: new requests appended at the end of "Shadman - tests".
  - `docs/postman/postman_env.json`: probably no change (the variables already exist, see Facts).
  - `docs/postman/MCP_INSPECTOR_GUIDE.md`, `docs/postman/TEST_SHEET.md`: new rows and sections appended.
  - Not touched: `app/main.py`, which already mounts `/mcp` with JWT and needs no change.

### Contract (from the code; live `/openapi.json` not fetched, see Facts)

Pattern of the existing tools (`app/mcp_server.py`): `@mcp.tool(title=..., annotations=
ToolAnnotations(read_only_hint=True, open_world_hint=False), description=...)`. The first
parameter is `ctx: Context`, which is not in the schema. The tool opens `get_sessionmaker()()`,
then `_current_user(ctx, db)`; with no user it returns `_not_available(...)`. A service `AppError`
becomes `ToolError("<CODE>: <message>")`. Bad input becomes `ToolError("Invalid input: ...")`
or the SDK's schema error. Success returns `{"status": "ok", **Out.model_dump(mode="json")}`.

| Tool | Service call (same as REST) | REST twin | Arguments (flat, snake_case) | Result |
|---|---|---|---|---|
| `estimate_yield` | `ml_service.get_site_yield_ml(db, user, site_id)` (+ maybe `yield_service.get_site_yield`, see question 1) | `GET /api/v1/sites/{site_id}/yield` and `/yield/ml` | `site_id: str = ""`, `site_name: str = ""` via `_resolve_site_id` (same as `get_site_resource`) | `{status: "ok", **SiteYieldMLOut}`: `physics_aep_mwh, physics_cf, corrected_aep_mwh, corrected_cf, factor, range_cf{low,high}, extrapolating, model{trained_on, loo_mae_cf, physics_mae_cf}, caveat, disclaimer`, plus `site_id, matched_reference, turbine_class_id, n_turbines, rated_power_kw, mean_ws_ms` |
| `search_docs` | `rag_service.search_docs(db, query, limit=limit)` | `GET /api/v1/docs/search?q=&limit=` | `query: str` (1–500 chars), `limit: int = 4` (1–20) | `{status: "ok", query, count, results:[{source, content, score}]}`, the REST `DocSearchOut` shape |
| `rank_sites` | `ranking_service.rank_bangladesh_sites(db, sort_by=..., turbine_class_id=...)` | `GET /api/v1/reference-sites/rank` | `sort_by` one of `physics_cf, corrected_cf, mean_ws_ms, physics_aep_mwh, corrected_aep_mwh` (default `physics_cf`); `turbine_class_id: str = "g36"` (1–32 chars) | `{status: "ok", **BangladeshRankingOut}`: `count, sort_by, turbine_class_id, rated_power_kw, sites[...] (rank, code, name, physics_cf, corrected_cf, range_cf, extrapolating, …), model, caveat, disclaimer` |

Errors (tool error `isError: true`, HTTP 200): unknown or someone else's site → `SITE_NOT_FOUND`;
bad `site_id` → `Invalid input`; blank `query` → `FieldValidationError` mapped to
`Invalid input: q: ...`; unknown turbine class → `TURBINE_CLASS_NOT_FOUND`; `sort_by` outside
the list → SDK schema error (a `Literal` type). Without a token `/mcp` stays 401, through the
unchanged `McpAuthMiddleware`.

### Tests required

- `tools/list` gives exactly 7 tools; no `ctx` in any schema; read-only annotations on the 3 new tools.
- `estimate_yield` equals REST `/yield/ml` (and its physics values equal `/yield`), for Cox's Bazar
  (`extrapolating: false`) and Sirajganj (`extrapolating: true`); disclaimer and caveat present;
  by `site_id`, by name and by code; other user's site → tool error; unknown or invalid site →
  tool error.
- `search_docs` equals REST `/docs/search` using the same fake embedder the RAG tests use
  (**unverified**: how `tests/test_rag.py` injects it); blank query → tool error; no hits →
  `status ok`, empty list; Gemini unavailable → see question 2.
- `rank_sites` equals REST `/reference-sites/rank` for the default and one other metric; Sirajganj
  `extrapolating: true`; unknown class → tool error; bad metric → tool error.
- 401 on `/mcp` without a token and with a bad token.
- Postman file checks: new requests appended last, wired like the existing MCP requests, every
  other folder byte-identical.
- `ruff check app tests`, `ruff format --check` on changed files, full `pytest` (report the count).

### Acceptance checks

- Postman (blueprint section 9): new requests appended at the end of "Shadman - tests", ids from
  29, named like the existing ones. For example: `MCP - Call estimate_yield - Cox's Bazar`,
  `- Sirajganj`, `- Unknown Name`, `- No Token`; `MCP - Call search_docs`, `- Empty Query`;
  `MCP - Call rank_sites`, `- Unknown Class`; `MCP - List Tools - 7 Tools`. Success requests
  compare with REST via `pm.sendRequest`, like the S7 requests. No existing request edited.
- `MCP_INSPECTOR_GUIDE.md`: new checklist rows 14+ for the 3 tools. `TEST_SHEET.md`: see question 4.
- MCP Inspector instructions in the final message (connect, tool list = 7, one call per tool).

### Risks

- `search_docs` calls Gemini: without `GEMINI_API_KEY`, or with Gemini down, it cannot work
  (REST answers 503 `RAG_UNAVAILABLE`). Tests must not call Gemini.
- `ranking_service` raises a plain `ValueError` for a bad metric. The tool's schema must
  reject it first, or the SDK hides it as a generic crash.
- Append-only Postman: some existing entries are now out of date (see Facts). The rule
  forbids fixing them in this step.
- Antigravity (Gemini-based) prefers flat schemas: keep `""` defaults, no `anyOf`/`null`.

### Dependencies

Pallab's P3, P4, P7 and P8 services are merged on `main` (verified). No new package.

---

## Facts found by inspection (2026-12-15, branch at `0712f31`)

- `main` = `origin/main` = `0712f31`; `feat/shadman-backend` was created from it. MCP work
  (`feat/mcp`, `feat/mcp-resolved`) is already merged into `main`.
- `app/mcp_server.py` (465 lines): 4 tools, `list_sites`, `list_turbine_classes`, `create_site`,
  `get_site_resource`. The reusable `_resolve_site_id(db, user, site_id, site_name)` exists.
  `MCPServer` is from mcp 2.3.0.
- Service functions (signatures read from the code):
  - `yield_service.get_site_yield(db, owner, site_id) -> SiteYieldOut` (physics only, no `extrapolating`).
  - `ml_service.get_site_yield_ml(db, owner, site_id) -> SiteYieldMLOut` (physics **and** ML
    values, `extrapolating`, `caveat`, `disclaimer`).
  - `rag_service.search_docs(db, query, *, limit=4, embed_fn=None) -> list[DocSearchHitOut]`.
    It raises `FieldValidationError("q", …)` on a blank query and `RagUnavailableError`
    (`RAG_UNAVAILABLE`, 502/503) without a key. The REST router wraps the hits as
    `DocSearchOut(query=q.strip(), count, results)`.
  - `ranking_service.rank_bangladesh_sites(db, *, sort_by="physics_cf", turbine_class_id="g36")
    -> BangladeshRankingOut`. It ranks the 10 **reference** sites, not the user's sites, so
    there is nothing to scope by owner. The REST route only requires a login.
- Routes (from `app/api/routers/*.py`; the live `/openapi.json` was **not** fetched because
  Docker Desktop was not running): `GET /api/v1/sites/{site_id}/yield`,
  `GET /api/v1/sites/{site_id}/yield/ml`, `GET /api/v1/docs/search` (`q` 1–500, `limit` 1–20,
  default 4), `GET /api/v1/reference-sites/rank` (`sort_by`, `turbine_class_id` 1–32, default g36).
- Groq chat already has tools named `get_yield`, `get_yield_ml`, `rank_bd_sites`
  (`app/services/chat_service.py`). The MCP names stay as the blueprint says.
- Postman on `main`: "Shadman - tests" is flat, 51 requests, the last 8 are
  `MCP - Call get_site_resource - …` (JSON-RPC ids 21–28). "Pallab - features" has 19
  requests. The environment already has `docsQuery`, `rankMetric`, `rankTurbineClass`,
  `coxBazarSiteId`, `sirajganjSiteId`, `mcpProtocolVersion`.
- Out of date on `main` (append-only rule, so not fixed in SB1): about 17 requests still
  soft-skip with "SKIPPED … not shipped yet" for yield, ML, summary and docs search, which are
  now shipped. The smoke request says `estimate_yield` is "not shipped yet (needs P3 + P4
  merged)". `MCP_INSPECTOR_GUIDE.md` row 2 says "Exactly **4** tools".
- `TEST_SHEET.md` has 5 fixed questions; Q2 names `estimate_yield`, Q4 names `rank_sites`.
- A stash `stash@{0}` ("feat/mcp: Postman repair + CURL_SMOKE_TEST (2026-12-13)") exists from
  before this prompt. Not used here.

---

## Open questions and answers

The numbered questions below are the ones the plan above refers to. The first plan text only
said "see question 1 / 2 / 4", so the wording here is rebuilt from what each reference asked.
The answers are Shadman's, given in chat on 2026-12-15.

**Question 1.** `estimate_yield` could return only the ML-corrected result (`GET /yield/ml`,
which already repeats the physics numbers) or the physics result (`GET /yield`) too. Which
should it return?
**Answer:** YES, return both together: the physics result and the ML-corrected result, plus the
`extrapolating` flag and the disclaimer "demo screening data, not bankable". Build it from the
same service functions behind `/yield` and `/yield/ml`. No new calculation logic.
*Built as:* `{status: "ok", physics: <SiteYieldOut>, ml: <SiteYieldMLOut>, extrapolating,
disclaimer}`. `physics` equals REST `/yield`, `ml` equals REST `/yield/ml`.

**Question 2.** `search_docs` needs Gemini for the query embedding. When Gemini is down,
rate-limited or has no key, what should the tool do (clean tool error, empty result, keyword
fallback)?
**Answer:** a clean, generic tool error in the style of the existing MCP tools. No stack trace,
no provider details, no fake results, no keyword fallback. Mirror how REST `/docs/search` fails
and say what that behaviour is.
*REST behaviour (code, not guessed):* `rag_service.RagUnavailableError` (code `RAG_UNAVAILABLE`)
becomes HTTP **503** (key missing, Gemini 429 or 5xx, network error) or **502** (Gemini rejected
the request, bad response) in the API error shape; the message is provider-specific, for example
"Gemini embeddings error 429." or "RAG embeddings are not configured (GEMINI_API_KEY is empty)."
A blank query is 422 `VALIDATION_ERROR`. *Tool behaviour:* the same cases give a tool error
`RAG_UNAVAILABLE: Documentation search is not available right now. Try again later.` (same code,
message without the provider text). A blank query gives `Invalid input: query: Query must not
be blank. (value_error)`.

**Question 3.** The plan file does not contain a question 3, and none was answered in chat.
**Answer:** none recorded. I have no open question of my own for this step.

**Question 4.** What should SB1 do to `TEST_SHEET.md`, `MCP_INSPECTOR_GUIDE.md` and the
"Shadman - tests" Postman folder, given the append-only rule and tests that pin their content?
**Answer:** only APPEND rows or sections for the three tools, in the existing format. Never edit
existing rows. Expected: the server lists 7 tools, and `/mcp` without a token returns 401. Any
test that pins the exact list of Postman requests or folders: keep the existing entries pinned,
allow new ones after them, with the smallest change, and show before and after.
*Done:* see "Tests changed to allow the new entries" in the final message of SB1; `TEST_SHEET.md`
and `MCP_INSPECTOR_GUIDE.md` got a new section at the end; 13 requests were appended to the end
of "Shadman - tests".

### Known side effect (not fixed, by the append-only rule)

The existing Postman request "MCP - List Tools" checks for exactly 4 tools and will now fail that
one check. The new request "MCP - List Tools - 7 Tools" checks for 7. The old request and the
text "Exactly **4** tools" in `MCP_INSPECTOR_GUIDE.md` row 2 were left unchanged.
