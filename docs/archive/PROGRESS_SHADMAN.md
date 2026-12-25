# PROGRESS — Shadman (MCP server + Postman tests)

Plan: `docs/PLAN_SHADMAN.md`. Update this file at the end of every step.

## Steps

- [x] **S1** Plan/progress files; Postman token auto-save on Login/Refresh; status + field checks on all existing requests; "Shadman - tests" folder
- [x] **S2** MCP skeleton: `app/mcp_server.py` with `list_sites`; mount at `/mcp` with the lifespan fix
- [x] **S3** JWT middleware on `/mcp`; tests for 401 and success
- [x] **S4** Tools `list_turbine_classes` and `create_site`
- [x] **S5** MCP Inspector test guide (`docs/postman/MCP_INSPECTOR_GUIDE.md`)
- [x] **S5b** `docs/MCP_CONNECT_ANTIGRAVITY.md` for Pallab
- [x] **S6** Postman tests for Pallab's endpoints (contract + negative tests) and chat/summary checks; 5-question test sheet in `docs/postman/`
- [x] **S7** Tool `get_site_resource` (by `site_id` or `site_name`), Postman MCP requests, guides updated
- [ ] **S7b** Tool `estimate_yield` (waits for Pallab's P3 physics yield **and** P4 ML correction + `/yield/ml` on `origin/main`; rechecked three times on 2026-12-09: not merged)
- [ ] **S8** Tools `search_docs` and `rank_sites` (needs Pallab's services merged; rechecked three times on 2026-12-09: not on any branch)
- [ ] **S9** Live run notes, MCP section for the team manual, final export of collection and environment

## Manual tasks (only Shadman can do these)

- [ ] S1: import the collection + environment in Postman, fill `adminEmail`/`adminPassword`, run the Collection Runner, check it passes
- [ ] S1: tell Pallab that the pre-existing requests (Health, Authentication, Turbine Classes, Sites, Chat) now have test scripts and that a "Shadman - tests" folder exists
- [ ] S1: commit and push the branch (commands in the S1 summary), open a PR
- [ ] S2: restart the stack with the new image (`docker compose up --build`), run pytest, send
  Postman "Shadman - tests / MCP - Initialize", optionally try MCP Inspector (no token needed until S3)
- [ ] S2: commit + push the branch, open a PR (merge `origin/main` first)
- [ ] S3: in Postman run Login, then "Shadman - tests" (MCP - Initialize, MCP - Initialize - No
  Token, MCP - List Tools, MCP - Call list_sites); optionally MCP Inspector with header
  `Authorization: Bearer <accessToken>`
- [ ] S3: tell Pallab `/mcp` now needs `Authorization: Bearer <access token>` (30-minute tokens)
- [ ] S4: in Postman run Login, then "Shadman - tests / MCP - List Tools", "MCP - Call
  list_turbine_classes", "MCP - Call create_site" (sets `mcpSiteId`), "MCP - Call create_site -
  Invalid"; re-import the environment or add the empty variable `mcpSiteId` by hand
- [ ] S4: delete the "MCP Postman Site" sites the runs create when no longer wanted (each run of
  "MCP - Call create_site" adds one; e.g. Sites / Delete Site with `siteId` = `{{mcpSiteId}}`)
- [ ] S5: follow `docs/postman/MCP_INSPECTOR_GUIDE.md` in the Inspector web UI (sections 3–4,
  checklist rows 1–10; the Tools-tab labels and whether "Close" keeps the header are not
  verified yet — note what you see); delete the "Inspector Test Site" afterwards; remove the
  header row (or the `aeolus-local` entry) from the Inspector when done
- [ ] S5: in Postman run Login, then "Shadman - tests / MCP - Initialize - Latest Protocol" and
  "MCP - Notifications Initialized" (no new environment variables)
- [ ] S5b: read `docs/MCP_CONNECT_ANTIGRAVITY.md`, then send it to Pallab (link to the file on
  the branch / PR; no token in the message)
- [ ] S5b: Pallab connects from Antigravity (global `~/.gemini/config/mcp_config.json`) and
  reports back: tool count shown, the 3 prompts' answers (prompts 2/3 must say "no such tool",
  no numbers), the exact reload button, the protocol version if visible, and what Antigravity
  shows on a 401 (OAuth attempt or plain error)
- [ ] S5b: in Postman run Login, then "Shadman - tests / MCP - Smoke - Antigravity Prompt
  Tools" (no new environment variables)
- [ ] S6: seed the admin's Bangladesh sites (the local admin has none named "Cox's Bazar" /
  "Sirajganj" yet): `docker compose exec api python -m app.cli seed-sites`; re-import the
  environment or add the empty variables `coxBazarSiteId`, `sirajganjSiteId` by hand
- [ ] S6: in Postman run Login, then the folder "Shadman - tests" (or the whole collection in the
  Runner). Expected today: reference-sites/resource/chat checks pass; Yield, Yield ML, Summary
  and Docs Search requests say "SKIPPED: … not shipped yet" (until Pallab merges them); the chat
  requests say whether chat is configured (200) or not (503). Note anything else that fails
- [ ] S6: check that the SSE request ("Chat Stream - SSE") shows the raw `data:` lines in Postman
  (not verified in the Postman app itself; see Decisions)
- [ ] S6: ask the 5 questions of `docs/postman/TEST_SHEET.md` once site-aware chat / summary / S7
  tools exist and fill in its results table
- [ ] S6: tell Pallab the contract differences found (list under "S6" in Decisions): snake_case,
  `{count, sites, disclaimer}`, `plant_capacity_mw`, extra keys on resource and yield; ask him
  the open questions 5–7 below
- [ ] S7: seed the admin's sites if not done (`docker compose exec api python -m app.cli
  seed-sites`; the local admin had none on 2026-12-09). Code is bind-mounted (`docker compose
  restart api` if tools/list still shows 3 tools). Then in Postman run Login and the 8 new
  "Shadman - tests / MCP - Call get_site_resource - …" requests plus "MCP - Smoke - Antigravity
  Prompt Tools" (it now fails if `get_site_resource` is missing)
- [ ] S7: Inspector checklist rows 11–13 in `docs/postman/MCP_INSPECTOR_GUIDE.md` (and the new
  CLI command); rerun `docs/postman/TEST_SHEET.md` questions 1–3 through Antigravity/Inspector
  (Q2 resource should now be answered by `get_site_resource`; Q3 yield still has no tool)
- [ ] S7: tell Pallab the MCP tools changed: 4 tools now (`get_site_resource` takes `site_id` or
  `site_name`), prompt 2 now expects real values; `estimate_yield` waits for his P3 + P4 merge;
  the S7 Postman requests were appended at the end of "Shadman - tests" (his folder untouched)
- [ ] S7b/S8 check: ask Pallab to merge P3 (`feat/p3-physics-yield`, PR not opened) and to say
  where P4 (ML correction service + `GET /sites/{id}/yield/ml`) and P7 (`search_docs` service +
  `GET /docs/search`) will live and whether he ships a `rank_sites` service (open question 8);
  start the next session once at least one of them is on `origin/main` (second check, same
  day: still nothing merged — ping Pallab before starting another S7b/S8 session; third
  check, same day: still nothing — **do not start another S7b/S8 session until Pallab says
  P3+P4 or P7 is on `origin/main`**)
- [ ] Every step: run Docker (`docker compose up --build`), run Postman and (from S2) MCP Inspector
- [ ] Every step: get fresh tokens (Login) — access tokens last 30 minutes
- [ ] Every PR: `git fetch origin` + `git merge origin/main` before opening it; push; open the PR
- [ ] After the MCP branch is merged: tell Pallab so he can connect from Antigravity

## Decisions and findings

- 2026-12-09 (S1) Working branch is `feat/mcp` (the session started on it; CLAUDE.md says never
  switch branches). The plan's branch rule names `mcp`/`postman`/`mcp-<topic>` — see Open
  questions.
- 2026-12-09 (S1) `git fetch origin` + fast-forward of `feat/mcp` to `origin/main` (a9bacc2,
  Pallab's PR #13: reference-sites + site resource) before editing Postman.
- Login and Refresh return `TokenPairOut` in camelCase: `accessToken`, `refreshToken`,
  `tokenType` ("bearer"), `expiresIn` (seconds). The saving script already existed; S1 added
  tests and a new env variable `accessTokenExpiresAt` (ISO time the access token expires).
- Auth: the collection has collection-level Bearer auth `{{accessToken}}`; every authenticated
  request inherits it (no per-request auth block). Login, Refresh and Health use `noauth`.
  Nothing needed changing.
- Collection Runner safety (no request reordered):
  - **Change Password** has a pre-request script that skips it (`pm.execution.skipRequest()`)
    when `newAdminPassword` is empty, so a run never changes the admin password by accident.
  - **Delete Site** test script checks the deleted id now returns 404 `SITE_NOT_FOUND`, then
    creates a fresh "Test Site" and saves its id as `{{siteId}}`, so List Turbines, Replace
    Turbines, Generate Layout, Move Turbine and Pallab's Get Site Resource still have a site.
  - **Logout** runs after Refresh and revokes the refresh token; the access token stays valid
    for the rest of the run.
- Rate limits: Login and Refresh share `login_limit` (5/min per IP); chat has `chat_limit`.
  Running the collection more than ~5 times a minute will hit 429 on Login.
- Chat tests expect 200 + non-empty `text/plain` body: they fail with 503 if `GROQ_API_KEY` is
  not set in the running API. There is also `POST /api/v1/chat/stream` (SSE) with no Postman
  request yet (not Shadman's endpoint; leave to Pallab or S6).
- Pallab's shipped resource endpoints differ from the plan's contract (the code wins; S6 must
  test the real shape):
  - JSON is **snake_case** (plain `BaseModel`, not `CamelModel`) — unlike the rest of the API.
  - `GET /reference-sites` returns an object `{count, sites, disclaimer}`, not a bare list;
    capacity field is `plant_capacity_mw` (contract said `capacity_mw`); `source` is present.
  - `GET /sites/{id}/resource` also returns `site_id`; `matched_reference` also has `name`,
    `state`. Disclaimer text: `"demo screening data, not bankable"`.
- "Shadman - tests" folder (last in the collection, so it runs last): Get Current User - No
  Token (401 `NOT_AUTHENTICATED`), Get Site - Unknown Id (404 `SITE_NOT_FOUND`), Create Site -
  Invalid Body (422 `VALIDATION_ERROR`).

- 2026-12-09 (S2) **mcp SDK is 2.3.0** (`mcp>=2.3` in `pyproject.toml`, `uv.lock` updated).
  In mcp 2 `FastMCP` was renamed **`MCPServer`** (`from mcp.server.mcpserver import
  MCPServer`); `mcp.server.fastmcp` raises `ModuleNotFoundError` on import. We use
  `MCPServer` (same decorator API: `@mcp.tool(title=..., description=...)`). Ref:
  https://py.sdk.modelcontextprotocol.io/v2/migration/#fastmcp-renamed-to-mcpserver
- (S2) `/mcp` wiring: `build_mcp_asgi_app()` in `app/mcp_server.py` calls
  `mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True,
  json_response=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))`
  and returns the Starlette app + `mcp.session_manager`. `create_app()` adds the SDK's single
  route to the FastAPI router (`app.router.routes.extend(mcp_app.routes)`) instead of
  `app.mount(...)`: `Mount("/mcp")` only matches `/mcp/...` (307 redirect for `/mcp`) and a
  `Mount("/")` would swallow unknown paths and break the JSON 404 shape
  (`test_unknown_route_is_404_shape`). Lifespan: `AsyncExitStack` around the existing startup,
  `await stack.enter_async_context(app.state.mcp_session_manager.run())`. Alembic still runs
  before uvicorn (compose/Dockerfile command) — unchanged.
- (S2) A session manager's `run()` can be entered only once, so a new one is built per
  `create_app()` (tests build one app per test).
- (S2) **Stateless + JSON responses**: no `Mcp-Session-Id`; every POST stands alone (survives
  Render sleeps/restarts, no per-session memory). Required request headers:
  `Content-Type: application/json`, `Accept: application/json, text/event-stream`; after
  initialize clients send `MCP-Protocol-Version`. Initialize with `2025-06-18` echoes it back;
  the SDK's newest is `2026-07-28` (`mcp_types.LATEST_PROTOCOL_VERSION`); initialize with that
  negotiates down to `2025-11-25`. An `MCP-Protocol-Version` header outside the handshake
  versions is routed to the SDK's "modern" (2026) entry point.
- (S2) DNS-rebinding protection is **off**: with the SDK default (`host="127.0.0.1"`) only
  `localhost`/`127.0.0.1` Host headers are accepted, which breaks Render and the TestClient.
  Until S3 `/mcp` is **unauthenticated** (local dev only; do not deploy S2 alone).
- (S2) **User until S3 (decided with Shadman):** tools act as the oldest active user
  (`_current_user()` in `app/mcp_server.py`, `ORDER BY created_at, id`). No user →
  `{"status": "not_available", "reason": ...}`. S3 replaces `_current_user` with the JWT user.
  Note for S3: in stateless mode the tool runs in the session manager's task group, not the
  request task, so a ContextVar set by middleware may not reach it; the starlette request is
  available as `ctx.request_context.request` (a tool can take `ctx: Context`), so the middleware
  can put the user id in `scope["state"]` and the tool read it there. Verify in S3.
- (S2) `list_sites` returns `{"status": "ok", "count", "sites"}`; each site is
  `SiteOut.model_dump(mode="json", by_alias=True)` — the same camelCase shape as
  `GET /api/v1/sites`. Sync tool: the SDK runs it in a worker thread (`anyio.to_thread`).
  Results come back as `structuredContent` plus the same JSON as a text block.
- (S2) Postman: `git fetch origin` — `origin/main` was still a9bacc2 (= branch base), nothing
  to merge. Added "Shadman - tests / MCP - Initialize" (POST `{{baseUrl}}/mcp`, inherits the
  collection Bearer auth so it keeps working in S3). No new environment variables (protocol
  version is a fixed body value). "Pallab - features" untouched (checked by the edit script).
- (S2) Unrelated: a `test.py` (Gemini call) exists at the repo root and fails `ruff check .`
  (W292). Not ours and not in `git status`; `ruff check app tests` passes.

- 2026-12-09 (S3) **`/mcp` requires the access JWT.** `McpAuthMiddleware` (pure ASGI class in
  `app/mcp_server.py`) wraps only the `/mcp` route's endpoint: `build_mcp_asgi_app()` replaces
  the SDK's `Route("/mcp", endpoint=StreamableHTTPASGIApp)` by `Route("/mcp",
  endpoint=McpAuthMiddleware(<same endpoint>))`. REST routes are untouched (test
  `test_rest_api_is_not_affected`). No change to `app/main.py` in S3.
- (S3) Verification reuses the REST code: `auth_service.user_from_access_token` (runs in
  `run_in_threadpool`, sync DB session). Codes match `app/api/deps.get_current_user`:
  no/malformed header (not `Bearer <token>`) → `NOT_AUTHENTICATED`; bad signature/garbage/
  refresh token/inactive or unknown user → `INVALID_TOKEN`; expired → `TOKEN_EXPIRED`. Body is
  `error_body(...)` (`{"error": {"code", "message", "details"}}`), headers from
  `UnauthorizedError` (`WWW-Authenticate: Bearer`). Refresh tokens are opaque random strings
  (not JWTs), so they fail decoding → `INVALID_TOKEN`. The request id header is still added
  by the outer `request_context` middleware.
- (S3) **How a tool gets the user (checked in the mcp 2.3.0 source):** both the handshake
  path (`streamable_http.py`) and the 2026 "modern" path (`_streamable_http_modern.py`) attach
  the Starlette `Request` as `ServerMessageMetadata(request_context=request)`;
  `ServerRunner._make_context` copies it to `ServerRequestContext.request`. A tool with a
  parameter annotated `ctx: Context` (`from mcp.server.mcpserver import Context`) gets it as
  `ctx.request_context.request`; the SDK finds that parameter by type
  (`find_context_parameter`) and leaves it out of the input schema (tested). The middleware
  writes the user id to `scope["state"]["mcp_user_id"]` (per-request copy); `_current_user(ctx,
  db)` reads it, loads the `User` and re-checks `is_active`. No ContextVar.
- (S3) **The "oldest active user" fallback is removed.** Without an authenticated user in the
  request (cannot happen over HTTP) `list_sites` returns `not_available`.
- (S3) CORS: `CORSMiddleware` (outside routing) answers browser preflights (`OPTIONS` with
  `Origin` + `Access-Control-Request-Method`) before `/mcp` is reached; the auth middleware
  also lets any `OPTIONS` through unauthenticated (the SDK then answers 405). Note: the app's
  CORS `allow_headers` is `Authorization, Content-Type, X-Request-ID` — a **browser-based** MCP
  client sending `MCP-Protocol-Version` from an allowed origin would fail preflight. Antigravity,
  MCP Inspector's proxy and Postman are not browsers-with-CORS, so nothing to change now (CORS
  config is outside Shadman's files; see Open questions).
- (S3) DNS-rebinding protection **stays off**: the SDK checks the `Host` header against an
  allow-list (default only localhost), so it would need Render's hostname configured (a new
  setting, outside Shadman's files) and `testserver` for TestClient. Its purpose is to stop a
  malicious web page from driving an *unauthenticated* local server; `/mcp` now requires a
  Bearer token that browsers never attach automatically, so the risk it covers is gone.
- (S3) Postman: `git fetch origin` — `origin/main` still a9bacc2, nothing to merge. Added to
  "Shadman - tests": "MCP - Initialize - No Token" (noauth, 401 + shape + header), "MCP - List
  Tools" (tools/list, `list_sites` present, empty input schema), "MCP - Call list_sites"
  (tools/call, `status` "ok", `count` == `sites.length`, site keys, text block == structured
  content). "MCP - Initialize" now saves the negotiated version to the new env variable
  `mcpProtocolVersion` (empty in the file); List Tools / Call list_sites send it as
  `MCP-Protocol-Version` and fall back to `2025-06-18` in a pre-request script if empty.
  "Pallab - features" and the pre-existing folders verified byte-identical by the edit script.
- (S3) Seen on origin: `origin/feat/p3-physics-yield` (Pallab, not merged to main yet) — S7
  depends on it.

- 2026-12-09 (S4) **`list_turbine_classes`** → `turbine_service.list_classes` (smallest
  first), each item `TurbineClassOut.model_dump(mode="json", by_alias=True)` — the same objects
  as `GET /api/v1/turbine-classes` (keys `id, name, D, H, rated, vin, vr, vout, rpmMin,
  rpmMax`; tested equal). REST returns a bare list, so the wrapper key was chosen:
  **`{status: "ok", count, turbineClasses}`** (camelCase like the REST JSON).
- (S4) **`create_site`** → builds `SiteCreate` and calls `site_service.create_site` (same code
  as `POST /api/v1/sites`). Returns **`{status: "ok", site}`**, `site` = `site_out(...)` dumped
  by alias (tested equal to `GET /api/v1/sites/{id}`). Visible to the caller in `list_sites`
  and REST, not to another user (tested).
- (S4) **Arguments are flat** (`lat, lon, name, radius, count, model, layout_dir`), not one
  nested `site` object: a nested pydantic model puts `$ref/$defs` in the input schema, which
  some LLM clients (Gemini-based ones such as Antigravity) handle poorly. **`layout_dir` is
  snake_case** (REST body: `layoutDir`): the SDK passes argument keys straight to Python
  parameter names, and a pydantic alias would break the call (`ArgModelBase.model_dump_one_level`
  uses the alias as the kwarg name). Limits and defaults come from the `SiteCreate` constants in
  `app/schemas/sites.py` (no new defaults): required `lat`, `lon`; `name` "New site", `radius`
  1800, `count` 12, `model` "g45", `layout_dir` 270. Each argument has a description; `ctx` is
  not in the schema (tested).
- (S4) **Invalid input = MCP tool error** (one approach for every case): HTTP 200, JSON-RPC
  `result` with `isError: true` and a text block, no `structuredContent`. Checked in the SDK
  source (mcp 2.3.0): `Tool.run` validates arguments against the generated pydantic model and
  turns a `ValidationError` into `ToolError`; `MCPServer._handle_call_tool` turns any `ToolError`
  into `CallToolResult(is_error=True, text=str(exc))`; any **other** exception becomes
  `UnexpectedToolError` with a generic text (details hidden). So:
  - schema-level (wrong type, out of range, missing `lat`/`lon`) → rejected by the SDK before
    the tool runs: text `Error executing tool create_site: 1 validation error for
    create_siteArguments
lat
  Input should be less than or equal to 85 [type=...]`;
  - `SiteCreate` validators (e.g. name of only spaces) and `FieldValidationError` from the
    service (unknown model) → the tool raises `ToolError`: text `Error executing tool
    create_site: Invalid input: model: Unknown turbine class 'g99'. (unknown_turbine_class)` —
    `field: message (type)` items joined by `; `, same field/type as REST `details.fields`;
  - any other `AppError` → `ToolError("<CODE>: <message>")`.
  A `{status: "invalid", errors}` result was not used: the SDK's own argument errors cannot
  produce it without overriding private SDK code, so the two would differ.
- (S4) Known differences from REST (small, on purpose or SDK-imposed): unknown extra arguments
  are **ignored** by the SDK (REST: 422 `extra_forbidden`) — `Context` has no public access to
  the raw arguments; the name length (1–48) is checked by the schema **before** spaces are
  stripped (REST strips first), so a padded name longer than 48 is rejected by MCP only.
- (S4) Tool annotations (hints for clients): `list_sites`, `list_turbine_classes`
  `readOnlyHint: true`; `create_site` `readOnlyHint: false, destructiveHint: false,
  idempotentHint: false`; all `openWorldHint: false`. `create_site` description starts with
  "CHANGES DATA" and says to call it only when asked and once per request.
- (S4) Postman: `git fetch origin` — `origin/main` still a9bacc2 (already in the branch),
  nothing to merge. Added to "Shadman - tests": "MCP - Call list_turbine_classes" (id 4),
  "MCP - Call create_site" (id 5; saves `mcpSiteId`; `pm.sendRequest` GET
  `/api/v1/sites/{id}` with `Bearer {{accessToken}}` from the environment must equal the tool's
  site), "MCP - Call create_site - Invalid" (id 6; model `g99` → `isError` true, text checks).
  Same headers and pre-request `mcpProtocolVersion` fallback as "MCP - List Tools"; inherit the
  collection Bearer auth. New env variable `mcpSiteId` (empty). Other folders and the existing
  Shadman requests verified byte-identical by the edit script.
- (S4) Live check (curl, running API, short-lived token minted in the container, no data
  changed): tools/list shows the 3 tools; list_turbine_classes → g36, g45, g62; create_site
  with `g99` and with `lat` 95 → `isError` texts as above.

- 2026-12-09 (S5) Guide location confirmed by Shadman: **`docs/postman/MCP_INSPECTOR_GUIDE.md`**.
- (S5) **MCP Inspector is now 2.18.0 ("v2")**, checked from its GitHub README/`package.json`,
  the docs at modelcontextprotocol.io, its web-client source, and **run live** (Shadman allowed
  `npx @modelcontextprotocol/inspector@2.18.0`): CLI against local `/mcp` and the web UI opened
  in a browser. Node engine `^22.23.4 || ^24.22.1 || >=26.12.1` (this machine: 26.12.1). v2
  differs from older guides: **no "Connection Type: Direct / Via Proxy", no proxy port, no
  `MCP_PROXY_AUTH_TOKEN`** (now `MCP_INSPECTOR_API_TOKEN`, a per-launch token for the
  Inspector's own API, printed in the launch URL `http://127.0.0.1:6274?MCP_INSPECTOR_API_TOKEN=…`).
  Its Node backend calls the MCP server, so AEOLUS CORS does not matter for it.
- (S5) UI labels seen in 2.18.0: "Add Servers" → "+ Add manually" → dialog "Add server"
  ("Server ID", "Transport" = "streamable-http", "URL", "Add"); card "Settings" → "Server
  Settings" → "Custom Headers" → "+ Add Header" (fields "Key"/"Value"; "Changes take effect on
  the next connect"); "Options" → "Protocol Era" Legacy (default, `2025-11-25` initialize) /
  Auto (probes `server/discover`) / Modern (`2026-07-28` sessionless); connect = a switch on the
  card. Not verified: Tools-tab layout and the run button ("Execute Tool" per docs), whether
  "Close" keeps headers, and where the header value is stored (`~/.mcp-inspector/mcp.json`
  and/or OS keychain).
- (S5) **Live results** (short-lived token minted in the container, never written to a file):
  CLI tools/list → 3 tools; list_turbine_classes / list_sites OK; create_site `g99`, lat 95,
  missing lat → `isError: true` with the S4 texts, CLI exit 5. All three eras (legacy, auto,
  modern) work. Inspector sequence in the API log: `POST /mcp` 200 (initialize), 202
  (`notifications/initialized`), `GET /mcp` 200 (`text/event-stream`, standalone stream),
  `POST /mcp` 200 (tools/…). No create_site success run live (no data change); pytest covers it.
- (S5) **401 in the Inspector looks like an OAuth failure.** Because `/mcp` answers 401 +
  `WWW-Authenticate: Bearer`, the Inspector starts OAuth discovery: GET
  `/.well-known/oauth-protected-resource/mcp`, `/.well-known/oauth-protected-resource`,
  `/.well-known/oauth-authorization-server`, `/.well-known/openid-configuration` (all 404 JSON),
  then `POST /register` 404 → card "Failed": `Dynamic Client Registration rejected (HTTP 404)`.
  Expected (no OAuth in AEOLUS); the real code is in the `POST /mcp` 401 body (Network panel).
  CLI: without `--stored-auth-only` it tries interactive OAuth ("Interactive OAuth requires a
  TTY..."); with it, exit 3 and the `NOT_AUTHENTICATED` body. Other OAuth-capable clients may
  behave the same; Antigravity with a static header is expected not to (check in S5b).
- (S5) Server side: initialize echoes every handshake version (`2024-11-05`, `2025-03-26`,
  `2025-06-18`, `2025-11-25`); an unknown version gets `2025-11-25`
  (`mcp_types.version.LATEST_HANDSHAKE_VERSION`). `notifications/initialized` → 202, empty body.
- (S5) Tests: new `tests/test_mcp_inspector.py` (12): the Inspector's Legacy sequence end to end
  (initialize 2025-11-25 → notification 202 → tools/list exactly 3 tools, no `ctx` → calls incl.
  create_site success and 3 invalid cases), each handshake version, unknown version, 401 with
  no/bad token on initialize and on the notification, guide has no JWT/long hex/bearer
  value/password and covers the checklist, Postman env secrets empty and no JWT in the Postman
  files, the two new Postman requests exist. The file tests skip if `docs/postman` is absent
  (it is in `.dockerignore`; docker compose bind-mounts it).
- (S5) Postman: `git fetch origin` — `origin/main` still a9bacc2, nothing to merge. Added to
  "Shadman - tests": "MCP - Initialize - Latest Protocol" (initialize `2025-11-25`, checks the
  echoed version, no Mcp-Session-Id; does not overwrite `mcpProtocolVersion`) and "MCP -
  Notifications Initialized" (202, empty body; same headers and pre-request fallback as "MCP -
  List Tools"). Both inherit the collection Bearer auth. No new environment variables. Edit
  script verified everything before "Shadman - tests" byte-identical and the existing Shadman
  requests unchanged.

- 2026-12-09 (S5b) **Antigravity MCP docs** (<https://antigravity.google/docs/mcp>, read
  2026-12-09; `/docs/mcp-servers` is 404). Confirmed: remote servers must use **Streamable
  HTTP**; legacy HTTP+SSE and the `httpUrl`/`sseUrl` fields are not supported. Layout
  `{"mcpServers": {"<id>": {"serverUrl": "...", "headers": {...}}}}` (`url` also accepted);
  optional `timeoutSeconds` (defaults: 5 min connect + list tools, 3 min per call),
  `disabled`, `enabledTools`, `disabledTools`. **Global file is `~/.gemini/config/mcp_config.json`**
  (not `~/.gemini/antigravity/...` — the plan only named the workspace file); workspace file
  `<workspace>/.agents/mcp_config.json`. IDE: … → MCP Servers → Manage MCP Servers → View raw
  config. Tools run in **Ask** mode by default (approve each call). It supports OAuth (PKCE,
  DCR/CIMD) for remote servers. **Not found in the docs:** the protocol version it sends, a
  tool limit, whether a 401 triggers OAuth discovery (likely, as with the Inspector, because
  we send `WWW-Authenticate: Bearer`), the exact IDE reload button (docs name a per-server
  "Restart" in the app and `/mcp` in the CLI).
- (S5b) The guide recommends the **global** config file: `.agents/` is not in `.gitignore`, so a
  workspace config with a real token could be committed (see Open questions).
- (S5b) Prompts 2/3 use `cox_bazar`, a **reference-site code**; MCP tools work on the user's
  sites. `seed-sites` gives the admin a site named "Cox's Bazar" (`BD_SITE_NAMES`), so S7's
  `get_site_resource`/`estimate_yield` should let the agent find it via `list_sites` (or accept
  a site name/code) — decide in S7.
- (S5b) Tests: new `tests/test_mcp_antigravity.py` (9): guide has no JWT/long hex/bearer
  value/password; its single JSON block parses with `serverUrl` + `headers` = `Bearer
  <ACCESS_TOKEN>` and no `httpUrl`/`sseUrl`/`oauth`/`type`; guide covers URLs, token, prompts,
  401 codes, troubleshooting; generic remote-client sequence (initialize → notification 202 →
  tools/list = 3 tools → list_sites with the 10 seeded sites incl. "Cox's Bazar") for each of the
  4 handshake versions (Antigravity's version unknown); placeholder token and refresh token as
  Bearer → 401 `INVALID_TOKEN`; Postman smoke request wired like "MCP - List Tools". Reuses the
  regexes/constants of `tests/test_mcp_inspector.py`. **When S7 adds tools,
  `EXPECTED_TOOLS` (in `test_mcp_inspector.py`) must be updated; both files use it.**
- (S5b) Postman: `git fetch origin` — `origin/main` still a9bacc2, nothing to merge. Added
  "Shadman - tests / MCP - Smoke - Antigravity Prompt Tools" (last; `tools/list`, id 20; same
  headers + pre-request fallback as "MCP - List Tools"; inherits the collection Bearer token):
  `list_sites` must be present; `get_site_resource` / `estimate_yield` are reported in the test
  name as "present" or "not shipped yet (S7)" without failing, and once present must have an
  object input schema; no `ctx` in any schema. No new environment variables. Edit script
  verified the file byte-identical up to "Shadman - tests" and the existing Shadman requests
  unchanged; 2-space indent, LF, trailing newline kept.

- 2026-12-09 (S6) `git fetch origin`: `origin/main` still a9bacc2 (= branch base), nothing to
  merge, no conflicts. Unmerged: `origin/feat/p3-physics-yield` (0a04688, P3 physics yield,
  Pallab's PR not opened/merged yet). `/yield/ml` (P4), site-aware chat (P5), `/summary` (P6)
  and `/docs/search` (P7) exist on **no** branch.
- (S6) **Decision (Shadman): write the tests for unshipped endpoints now and soft-skip them.**
  A route that does not exist answers 404 with the generic code `NOT_FOUND`; an unknown site on
  a shipped route answers 404 `SITE_NOT_FOUND` (checked live and in pytest). While the response
  is `404 NOT_FOUND`, the test reports `SKIPPED: <endpoint> not shipped yet …` and runs no
  checks; once Pallab merges, the full checks run without any edit. Shipped endpoints
  (reference-sites, resource, chat) are never soft-skipped.
- (S6) **Contract vs shipped (the code wins; tell Pallab):**
  - `GET /reference-sites`: `{count, sites, disclaimer}` (contract: bare list); snake_case;
    `plant_capacity_mw` (contract: `capacity_mw`); each row has 24 keys (contract lists 9),
    including `hub_height_m, rated_power_kw, weibull_a/k, mean_ws_ms, …, physics_cf,
    actual_aep_mwh, actual_cf, correction_factor, density_tier`. Optional `?state=` filter
    (2–16 chars; `X` → 422 `query.state`). 40 rows, 30 labelled (all US), 10 BD (none labelled)
    — holds.
  - `GET /sites/{id}/resource`: + `site_id`; `matched_reference` + `name`, `state`. Cox's Bazar
    (seeded site): mean 4.3148, k 2.1471, matched `cox_bazar` at 0 m — holds (±0.01).
  - `GET /sites/{id}/yield` (branch only): + `site_id`, `matched_reference`,
    `turbine_class_id`; AEP = n × rated_kw × CF × 8760 / 1000 (checked within rounding).
    Disclaimer = "demo screening data, not bankable". Pallab's branch also adds "Get Site
    Physics Yield" to "Pallab - features" (expect a Postman merge, different folder).
  - `/yield/ml`, `/summary`, `/docs/search`: tests follow the contract only. Assumptions made
    (marked in the request descriptions): ML `extrapolating` is false for Cox's Bazar (4.31 m/s
    is inside the training range 4.06–7.30 m/s of `app/data/ml_correction.json`) and true for
    Sirajganj; `model.trained_on` = 30; `factor` > 1; `range_cf` only checked as not null (shape
    unknown); summary 200 = `{summary, model_used}` non-empty, `bn` must contain Bangla script;
    summary 503 accepted with any error code (code unknown) and reported in the test name;
    `language: fr` → 422 naming `language`; docs search accepts a bare list **or**
    `{results: [...]}` (the test name says which); empty `q` → 422.
- (S6) Site ids: "Seeded Sites - Find Ids" (first S6 request) lists `GET /api/v1/sites` and
  saves the first site named "Cox's Bazar" → `coxBazarSiteId` and "Sirajganj" →
  `sirajganjSiteId` (names from `site_service.BD_SITE_NAMES`, created by `seed-sites`). Every
  request using them also has a pre-request `pm.sendRequest` that fills them if empty, and a
  test "… is set (run seed-sites …)" so an empty id cannot look like "not shipped". Stale ids
  after a DB reset are refreshed by the Find Ids request in a Runner run.
- (S6) Chat: "Chat - Reply Or Not Configured" and "Chat Stream - SSE" accept 200 or 503; the
  test name says "chat NOT available (503 CHAT_UNAVAILABLE: GROQ_API_KEY missing or all models
  busy): <message>" or checks the reply. SSE check: `text/event-stream`, every `data:` event is
  `thinking`/`token`/`error`, at least one token, no error, last line `data: [DONE]` (format
  checked live with curl; local API has a Groq key → 200). "Chat - Site-Aware Cox's Bazar" only
  reports whether the reply mentions 4.3 m/s (same route as plain chat, so it cannot detect
  P5); judge it by hand with the test sheet. The existing "Chat" requests were not changed.
- (S6) Postman: 30 requests appended to "Shadman - tests" after "MCP - Smoke - Antigravity Prompt
  Tools" (folder still last); env +`coxBazarSiteId`, `sirajganjSiteId` (empty). Written by an
  append-only script: the file before the first new request is byte-identical (diff shows only
  added lines), "Pallab - features" identical, 2-space indent, LF, trailing newline, non-ASCII
  kept. All 37 new scripts pass `node --check`. Not run in the Postman app/newman (newman not
  installed; not downloaded).
- (S6) `tests/test_mcp_antigravity.py`: the smoke request is no longer last in the folder; the
  check now asserts it follows "MCP - Notifications Initialized" and no MCP request comes after.
- (S6) Live check (short-lived local admin token minted in the container): reference-sites 401 /
  422, resource 422 / 404 `SITE_NOT_FOUND`, `/yield`, `/yield/ml`, `/summary`, `/docs/search`
  → 404 `NOT_FOUND` with and without a token, chat 401 / 422 / 200, chat/stream 200 SSE. The
  token was printed once in the agent's tool output by mistake (never written to a file;
  expired after 30 minutes).

- 2026-12-09 (S7) `git fetch origin`: `origin/main` still a9bacc2 (= branch base), nothing to
  merge, no conflicts. Merged on main: `resource_service.get_site_resource(db, owner, site_id)`.
  **Not merged:** P3 `app/services/yield_service.py` only on `origin/feat/p3-physics-yield`
  (0a04688); **no** ML correction service or `GET /sites/{id}/yield/ml` on any origin branch
  (only `app/data/ml_correction.json`). Branches checked read-only (`git ls-tree`/`git diff`).
- (S7) **Decision (Shadman): build `get_site_resource` now; `estimate_yield` waits** (step S7b)
  until P3 and P4 are both on `origin/main`. No yield/ML values are produced or invented.
- (S7) **Decision (Shadman): site lookup = `site_id` OR `site_name`.** Both optional plain
  strings defaulting to `""` (no `anyOf`/`null` in the schema, easier for Gemini-based
  clients); exactly one must be given. `site_name` matches the caller's site names
  case-insensitively, ignoring surrounding/repeated spaces and the curly apostrophe (’ = ');
  a seeded reference code (`cox_bazar`, any case) also matches via `site_service.BD_SITE_NAMES`
  (→ "Cox's Bazar"). 0 matches → tool error `SITE_NOT_FOUND: the user has no site named '…'.
  Call list_sites … (run seed-sites …)`; >1 → `AMBIGUOUS_SITE_NAME: N of the user's sites are
  named '…' (ids: …). Ask the user which one, then pass its site_id.`; both/neither given →
  `Invalid input: give exactly one of site_id or site_name …`; malformed id → `Invalid input:
  site_id: Input should be a valid UUID (uuid_parsing)`; unknown or other user's id →
  `SITE_NOT_FOUND: Site '<id>' does not exist.` (same code as REST 404). Helper
  `_resolve_site_id` is reusable by `estimate_yield` (S7b). Max lengths: `site_id` 64,
  `site_name` 100 (schema-level errors from the SDK).
- (S7) `get_site_resource` returns `{"status": "ok", **SiteResourceOut.model_dump(mode="json")}`:
  the shipped snake_case keys (`site_id, matched_reference{code,name,state,distance_m},
  weibull_a, weibull_k, mean_ws_ms, dominant_dir_deg, quarterly_mean_ws{q1..q4},
  monthly_std_ms, air_density, disclaimer`) and nothing else; tested equal to REST
  `/resource` for all 10 seeded sites. Annotations `readOnlyHint: true, openWorldHint: false`.
  The server `instructions` now mention the wind resource. Reference values: Cox's Bazar A
  4.8365, k 2.1471, mean 4.3148; Sirajganj A 4.0991, k 2.1039, mean 3.7482.
- (S7) Tests: new `tests/test_mcp_site_resource.py` (17 test functions incl. parametrized):
  schema (no ctx, no anyOf, nothing required), by id == REST, 5 name/code variants, Sirajganj,
  all seeded sites, user-created site by name, per-user isolation (id and name, both
  directions), unknown id/name, no sites → mentions seed-sites, ambiguous name lists ids,
  8 invalid-argument cases, 401 without/with bad token, and Postman checks (wiring, keys ==
  `SiteResourceOut` fields + status, REST comparison, every error needle found in the real
  tool-error text, expected values). `EXPECTED_TOOLS` (test_mcp_inspector.py) now has 4 tools.
  `test_postman_s6.py` / `test_mcp_antigravity.py` order checks now allow later appends.
- (S7) Postman: 8 requests appended at the end of "Shadman - tests" (ids 21–28): Cox's Bazar by
  `{{coxBazarSiteId}}`, By Code (`cox_bazar`), Sirajganj By Name (mean ≈ 3.75, k ≈ 2.10; the
  extrapolating warning belongs to `estimate_yield`, S7b), Unknown Name, Unknown Id, Invalid
  Id, No Site Given, No Token (`noauth`, 401). Success requests compare with REST via
  `pm.sendRequest` (`/resource`, minus `status`) and look up the seeded ids if empty. The smoke
  request now **requires** `get_site_resource` (args `site_id`, `site_name`, none required);
  `estimate_yield` stays soft-reported "not shipped yet (needs P3 + P4 merged)". No new env
  variables. Edit script (scratchpad, not committed) verified: every folder except "Shadman -
  tests" identical (JSON and bytes up to the folder), every existing Shadman request except the
  smoke request identical, top-level keys identical, 2-space indent, LF, trailing newline,
  non-ASCII kept; the file round-trips byte-identically through `json.dumps(indent=2,
  ensure_ascii=False)`. 18 scripts pass `node --check`. Not run in the Postman app.
- (S7) Docs: `docs/postman/MCP_INSPECTOR_GUIDE.md` (4 tools, rows 11–13, CLI command marked
  not run with the Inspector), `docs/MCP_CONNECT_ANTIGRAVITY.md` (tool table, 4 tools, prompt 2
  now expects ≈ 4.31 / 2.15 / A ≈ 4.84, prompt 3 still "no such tool").
- (S7) Live check (running API, token minted and used inside the container, never printed):
  tools/list → 4 tools; `cox_bazar` → `SITE_NOT_FOUND` (the local admin has **no seeded sites**
  yet), `Atlantis`/`{}`/`not-a-uuid` → the error texts above; no token → 401. The live success
  path is untested until `seed-sites` is run (pytest covers it).

- 2026-12-09 (S7b/S8 check) `git fetch origin`: `origin/main` still a9bacc2, already in
  `feat/mcp` (nothing to merge, no conflicts). Branches checked read-only (`git ls-tree`,
  `git diff --stat`): (a) P3 `app/services/yield_service.py` + `GET /sites/{id}/yield` only on
  `origin/feat/p3-physics-yield` (0a04688, based on main, unmerged); (b) **no** ML correction
  service or `/yield/ml` on any branch (only `app/data/ml_correction.json`); (c) **no**
  `search_docs` service or `/docs/search` on any branch; (d) **no** `rank_sites` service. No
  new branches since S7. **Nothing built** (plan: do not build on unmerged code); no change to
  `app/`, tests, Postman files or guides. Full suite still 376 passed.

- 2026-12-09 (S7b/S8 second check) `git fetch origin`: `origin/main` still a9bacc2 (= merge
  base of `feat/mcp`), no new commits to merge, no conflicts; no new origin branches. Remote
  heads unchanged: `feat/p3-physics-yield` 0a04688 (P3 yield service + `tests/test_yield_api.py`,
  unmerged). (b) ML correction service / `/yield/ml`, (c) `search_docs` / `/docs/search`, (d)
  `rank_sites`: on **no** branch (`git ls-tree` of every origin branch). **Nothing built**; no
  change to `app/`, tests, Postman files or guides. Full suite passes (376, exit 0).

- 2026-12-09 (S7b/S8 third check) `git fetch origin`: no new commits; `origin/main` still
  a9bacc2 (= merge base of `feat/mcp`), nothing to merge, no conflicts, no new origin branches.
  `git ls-tree -r` + `git grep` over every origin branch: (a) P3 `yield_service.py` /
  `tests/test_yield_api.py` only on `origin/feat/p3-physics-yield` (0a04688, unmerged); (b) ML
  correction service / `/yield/ml`, (c) `search_docs` / `/docs/search`, (d) `rank_sites`: on
  **no** branch (only `app/data/ml_correction.json`). **Nothing built**; no change to `app/`,
  tests, Postman files or guides. Full suite passes (376, exit 0).

## Open questions

1. Branch name: the session is on `feat/mcp`, the plan says `mcp`, `postman` or `mcp-<topic>`.
   Keep `feat/mcp`, or create `mcp` yourself (`git switch -c mcp`) before S2?
2. Pallab's resource endpoints use snake_case JSON while the rest of the API (and CLAUDE.md)
   uses camelCase. Should Pallab switch to `CamelModel`, or do S6/S7 follow snake_case?
   (Ask Pallab; S6 tests the real shape either way.)

3. CORS for browser-based MCP clients: add `MCP-Protocol-Version` (and `Mcp-Session-Id`,
   unused while stateless) to `allow_headers` in `app/main.py`? Not needed for Antigravity,
   Inspector or Postman. Owner: Pallab/Shadman decide; not changed in S3.

4. `.agents/` is not in `.gitignore`. Add `.agents/mcp_config.json` (or `.agents/`) so a
   workspace Antigravity config with a token cannot be committed? `.gitignore` is outside
   Shadman's files — ask Pallab / decide together.

5. (S6, for Pallab) `/summary`: which error code/status when the LLM is not configured or busy
   (tests accept any 503 today)? Is `range_cf` a `[low, high]` pair? Is `/docs/search` a bare
   list or `{results: [...]}`? Does `q` have a minimum length (tests expect `q=` → 422)?
6. (S6) When `/yield/ml` ships, is `extrapolating` exactly "mean wind speed outside the training
   range" (so Cox's Bazar false)? The S6 test assumes so.
7. (S6) The plan says contract tests "fail until shipped"; S6 soft-skips them instead (Shadman's
   decision). Revisit before the final export (S9): turn SKIPPED into failures then?
8. (S7, for Pallab) When will P3 (`feat/p3-physics-yield`) be merged, and where will the ML
   correction service (P4) live (module and function name, return shape incl. `range_cf`,
   `extrapolating`, `model{…}`)? Order of S7b (`estimate_yield`) vs S8 depends on which
   services land on `origin/main` first. Still unanswered at the S7b/S8 check (2026-12-09).

## Last step summary

**S7b/S8 third check (2026-12-09)**: unchanged — `origin/main` a9bacc2 (nothing to merge); P3
only on `origin/feat/p3-physics-yield`; P4 ML, P7 search and rank on no branch. Nothing built,
only this file updated. Full suite 376 passed. Next: wait for Pallab's merge before S7b/S8.


**S7b/S8 second check (2026-12-09)**: `origin/main` still a9bacc2 (nothing to merge); P3 only
on `origin/feat/p3-physics-yield`; P4 ML, P7 search and rank on no branch. Nothing built, only
this file updated. Full suite passes. Next: S7b/S8 once Pallab merges (ask him first).


**S7b/S8 check (2026-12-09)**: `origin/main` unchanged (a9bacc2, already merged). P3 only on
`origin/feat/p3-physics-yield`; P4 ML, P7 search and any rank service on no branch. Nothing
built, only this file updated. Full suite 376 passed. Next: S7b/S8 again once Pallab merges.


**S7 (2026-12-09)**: `origin/main` unchanged (a9bacc2); P3 yield unmerged, P4 ML service
nowhere, so only `get_site_resource` was built (Shadman's decision; `estimate_yield` → S7b).
`app/mcp_server.py`: tool `get_site_resource` (`site_id` OR `site_name`/seeded code, owner-scoped
via `resource_service.get_site_resource`, → `{status: "ok", …SiteResourceOut}`; errors are tool
errors) + reusable `_resolve_site_id`. New `tests/test_mcp_site_resource.py`; `EXPECTED_TOOLS`
= 4; order checks relaxed in two test files. Postman: 8 requests appended to "Shadman -
tests", smoke request now requires `get_site_resource`. Guides updated. Full suite 376 passed;
`ruff check app tests` and `ruff format --check` on changed files pass. Live: tool list and
error paths OK; success path needs `seed-sites` locally. Not run in Postman/Inspector/Antigravity.


**S6 (2026-12-09)** — Postman: 30 requests in "Shadman - tests" (seeded-id finder;
reference-sites and resource contract checks against the shipped shape; yield from Pallab's
branch; yield/ml, summary en/bn, docs search from the contract with a "not shipped yet"
soft-skip; per-endpoint 401/404/422 negatives; chat 200-or-503, SSE stream, site-aware
report) + env `coxBazarSiteId`, `sirajganjSiteId`. New `docs/postman/TEST_SHEET.md` (5 fixed
questions, expected facts, failures, results table). New `tests/test_postman_s6.py` (17 tests);
`tests/test_mcp_antigravity.py` order check adjusted. Full suite 347 passed; `ruff check app
tests` and `ruff format --check` pass. Not yet run in Postman (manual task). No change to `app/`.


**S5b (2026-12-09)** — New `docs/MCP_CONNECT_ANTIGRAVITY.md` for Pallab (server facts and
tools now/S7/S8, what Antigravity's docs confirm vs not, fresh token via Postman or the login
endpoint, global config block with `<ACCESS_TOKEN>`, connection check, 3 test prompts with
expected results today and after S7, troubleshooting). New `tests/test_mcp_antigravity.py`
(9 tests). Full suite 330 passed; `ruff check app tests` and `ruff format --check` pass.
Postman: 1 new request in "Shadman - tests"; not yet run in Postman (manual task). No change
to `app/`. Not tested with Antigravity itself (Pallab's manual task).


**S5 (2026-12-09)** — New `docs/postman/MCP_INSPECTOR_GUIDE.md` (Inspector 2.18.0: prerequisites,
token via Postman Login with placeholders only, web UI connect with a custom `Authorization`
header, 10-row checklist with expected results, the same checks from the CLI, Render notes,
troubleshooting incl. the OAuth-looking 401). Checked live with the Inspector CLI and web UI.
New `tests/test_mcp_inspector.py` (12 tests). Full suite 321 passed; `ruff check app tests`
and `ruff format --check` pass. Postman: 2 new requests in "Shadman - tests"; not yet run in
Postman (manual task). No change to `app/`.


**S4 (2026-12-09)** — `app/mcp_server.py`: tools `list_turbine_classes` (→ `{status, count,
turbineClasses}`) and `create_site` (flat arguments with the `SiteCreate` limits/defaults,
`site_service.create_site`, → `{status, site}`; invalid input → MCP tool error `isError: true`
with field-naming text); tool annotations added (also on `list_sites`).
`tests/test_mcp_server.py`: 45 tests (+23: schemas, list_turbine_classes == REST, create_site
success/visibility/isolation, defaults == REST, outside-region warning, 12 out-of-range/type
cases, missing lat/lon, unknown model, blank name, 401 for both new tools). Full suite 309
passed; `ruff check app tests` and `ruff format --check` on changed files pass. Postman: 3 new
requests + env `mcpSiteId`; not yet run in Postman (manual task).

**S3 (2026-12-09)** — `/mcp` protected by `McpAuthMiddleware` (`app/mcp_server.py`), reusing
`auth_service.user_from_access_token`; 401 in the standard error shape with
`WWW-Authenticate: Bearer`. `list_sites` takes `ctx: Context` and lists only the caller's
sites (oldest-user fallback removed). `tests/test_mcp_server.py` rewritten: 22 tests (success
with token; no token ×3 methods, malformed header ×5, garbage, forged signature, expired,
refresh-as-access, inactive user → 401; per-user isolation; REST unaffected; CORS preflight).
Full suite 286 passed; `ruff check app tests` and `ruff format --check` pass. Live check: curl
without token → 401 NOT_AUTHENTICATED. Postman: 3 new MCP requests + env `mcpProtocolVersion`;
not yet run in Postman (manual task).

Previous: **S2 (2026-12-09)** — Added `mcp` 2.3.0 (`pyproject.toml`, `uv.lock`; image rebuilt).
New `app/mcp_server.py` (`MCPServer` "aeolus", tool `list_sites` → `site_service.list_sites`,
temporary user = oldest active user). `app/main.py`: `/mcp` route + session manager in the
lifespan via `AsyncExitStack`. New `tests/test_mcp_server.py` (7 tests: initialize, no
redirect on `/mcp`, tools/list, tools/call with a site / empty / no user, unknown tool).
Full suite: 271 passed; `ruff check app tests` and `ruff format --check` pass. Verified live
with curl against the running API (initialize, tools/list, tools/call). Postman: "MCP -
Initialize" in "Shadman - tests"; not yet run in Postman — manual task above.

Previous: **S1 (2026-12-09)** — Created `docs/PLAN_SHADMAN.md` and this file. Postman: token
auto-save + tests on Login/Refresh, status + field checks on all 21 pre-existing requests,
Runner safety for Change Password and Delete Site, "Shadman - tests" folder (3 negative
requests), env variable `accessTokenExpiresAt`. Backend pytest: all passed.
