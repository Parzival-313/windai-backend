# MCP Inspector test guide — AEOLUS `/mcp`

For Shadman. How to check the AEOLUS MCP server by hand with the official
[MCP Inspector](https://github.com/modelcontextprotocol/inspector), in the web UI and from
the command line (CLI).

**No secrets in this file, ever.** `<ACCESS_TOKEN>` is a placeholder: paste a real token only
into the Inspector or your terminal, never into a file you commit.

## What the server is

| Fact | Value |
|---|---|
| URL (local) | `http://localhost:8000/mcp` |
| URL (Render) | `https://<RENDER_SERVICE>.onrender.com/mcp` (placeholder; fill in at S9) |
| Transport | Streamable HTTP, **stateless** (no `Mcp-Session-Id`), answers are plain JSON |
| Auth | Header `Authorization: Bearer <ACCESS_TOKEN>` (the REST API's access token, valid 30 minutes) |
| Tools | `list_sites`, `list_turbine_classes`, `create_site`, `get_site_resource` and ten more, 14 in all (sections 9 and `../api/site-design.md`) |
| Protocol versions | `2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25` (initialize handshake) and `2026-07-28` (sessionless) |

## Which Inspector this guide is for

Checked on 2026-12-09 against **MCP Inspector 2.18.0** (the "v2" line, npm `latest`): the web
UI was opened and the CLI was run against the local server. Older guides and blog posts
describe **v1** (a "Connection Type: Direct / Via Proxy" option, a proxy on port 6277, a
`MCP_PROXY_AUTH_TOKEN`). v2 has none of these: its own Node backend connects to the server,
and the browser only talks to the Inspector. If you see the v1 screens, you are running
`@modelcontextprotocol/inspector@v1-latest`; this guide does not cover them.

Labels quoted in "double quotes" below were seen in the 2.18.0 UI or `--help`, except where a
line says **(not verified)**.

## 1. Prerequisites

1. Docker stack up, with the current code:

   ```powershell
   docker compose up --build
   ```

   Check: `GET http://localhost:8000/health` answers 200 (Postman: **Health**).
2. At least one user exists (the admin from `.env` bootstrap, or
   `docker compose exec api python -m app.cli create-admin`). Optional sample sites:
   `docker compose exec api python -m app.cli seed-sites`.
3. Node.js that matches the Inspector's engine range `^22.23.4 || ^24.22.1 || >=26.12.1`
   (from its `package.json`). Check:

   ```powershell
   node --version
   ```

   `npx` comes with Node. The first `npx` run downloads the Inspector from npm.

## 2. Get a fresh access token (Postman)

1. In Postman, select the **AEOLUS local** environment (fill `adminEmail` / `adminPassword`
   there once; never in the collection file).
2. Send **Authentication / Login**. Its test script saves the token to the environment
   variable `accessToken` and its expiry time to `accessTokenExpiresAt`.
3. Copy the *current value* of `accessToken` from the environment. That is your
   `<ACCESS_TOKEN>`.
4. Tokens last **30 minutes**. When the Inspector starts failing with `TOKEN_EXPIRED`, send
   Login again and replace the header value.

To keep the token out of your PowerShell history when using the CLI, read it into a variable
instead of typing it into a command (paste when asked):

```powershell
$env:AEOLUS_TOKEN = Read-Host "Access token"
```

## 3. Start the Inspector (web UI)

```powershell
npx @modelcontextprotocol/inspector
```

It prints something like:

```text
MCP Inspector Web is up and running at:
   http://127.0.0.1:6274?MCP_INSPECTOR_API_TOKEN=<INSPECTOR_TOKEN>
   ...
   Auth token: <INSPECTOR_TOKEN>
```

- Open **that exact URL** (it normally opens by itself). `<INSPECTOR_TOKEN>` is a random
  per-launch token that protects the Inspector's *own* local API. It has nothing to do with
  AEOLUS and is not the access token. A new one is made on every launch.
- Port 6274 is the UI; 6275 is its MCP Apps sandbox. Do not set `DANGEROUSLY_OMIT_AUTH`.

### Add the AEOLUS server

1. Top right of "Servers": **"Add Servers"** → **"+ Add manually"**.
2. Dialog **"Add server"**:
   - "Server ID": `aeolus-local` (letters, numbers, hyphens, underscores)
   - "Transport": choose **"streamable-http"** (other choices: "stdio (local process)",
     "sse (Server-Sent Events)")
   - "URL": `http://localhost:8000/mcp`
   - Click **"Add"**. The card shows "HTTP · Streamable HTTP" and "Disconnected".

   The entry is saved in `~/.mcp-inspector/mcp.json` (path shown in the Remove dialog),
   outside the repo. The Inspector docs say headers "are saved in the catalog as written"; the
   UI footer also shows "Secrets: OS keychain". Where exactly the header value ends up was
   **not verified** — assume the token is stored on your machine: never copy that file into
   the repo, and delete the header row when you are done (the token expires after 30 minutes
   anyway).
3. On the `aeolus-local` card click **"Settings"** → dialog **"Server Settings"**:
   - Open **"Custom Headers"** → **"+ Add Header"**. Row fields: "Key" = `Authorization`,
     "Value" = `Bearer <ACCESS_TOKEN>` (the word `Bearer`, one space, the token).
     The UI notes: "Changes take effect on the next connect."
   - Optional: **"Options" → "Protocol Era"**: "Legacy" (default, the `2025-11-25`
     initialize handshake), "Auto" (probes `server/discover`, falls back to legacy) or
     "Modern" (`2026-07-28`, sessionless). AEOLUS works with all three (checked with the CLI).
   - Close the dialog with "Close". **(not verified)** whether headers are kept on Close
     without another button: reopen "Settings" and check the header row is still there.
4. Connect with the **switch** on the card (its label is `Connect or disconnect
   "aeolus-local"`). Expected status: connected (green). On failure the card says "Failed"
   with a red message — see Troubleshooting.
5. The right-hand **"Network"** panel lists every HTTP request with its status; use it to see
   401s and timings.

To remove the server later: "Remove" on the card → "Remove server?" → "Remove".

## 4. Checklist (web UI)

Tick each line. "Expected" is what the server sends; the exact way the UI draws it may differ.

| # | Check | How | Expected |
|---|---|---|---|
| 1 | Connect / initialize | Switch on (Protocol Era "Legacy") | Connected. Network: `POST /mcp` 200 (initialize), `POST /mcp` 202 (`notifications/initialized`), `GET /mcp` 200 (notification stream, `text/event-stream`). Server info `aeolus` / "AEOLUS wind screening"; negotiated version `2025-11-25`; instructions mention "not bankable". |
| 2 | tools/list | Tools tab (heading "Tools" with a count; "Search tools...") **(tab name/route not verified)** | Exactly **4** tools: `list_sites`, `list_turbine_classes`, `create_site`, `get_site_resource`. Each has a title and description. `list_sites` and `list_turbine_classes`: no arguments. `create_site`: `lat`, `lon` required; `name`, `radius`, `count`, `model`, `layout_dir` optional with defaults. `get_site_resource`: `site_id` and `site_name`, both optional strings (give exactly one). **No `ctx` argument anywhere.** Annotations: the two list tools and `get_site_resource` `readOnlyHint: true`; `create_site` `readOnlyHint: false`. |
| 3 | list_turbine_classes | Select it, run it (docs call the button "Execute Tool" — **not verified**) | Not an error. Structured result `{status: "ok", count: 3, turbineClasses: [...]}`, ids `g36`, `g45`, `g62` (smallest first), keys `id, name, D, H, rated, vin, vr, vout, rpmMin, rpmMax`. The text block holds the same JSON. |
| 4 | list_sites | Run with no arguments | `{status: "ok", count, sites}`; `count` = number of sites; only **your** user's sites, same objects as `GET /api/v1/sites`. |
| 5 | create_site success | `lat` 21.5, `lon` 91.9, `name` `Inspector Test Site`, `count` 4 (others default) | `{status: "ok", site}` with a new `id`, `model` `g45`, `radius` 1800, `layoutDir` 270, 4 turbines. **Creates a real site** — run once; see clean-up below. |
| 6 | create_site invalid: unknown model | `lat` 21.5, `lon` 91.9, `model` `g99` | Tool error, `isError: true`, text `Error executing tool create_site: Invalid input: model: Unknown turbine class 'g99'. (unknown_turbine_class)`. No site created. |
| 7 | create_site invalid: lat 95 | `lat` 95, `lon` 91.9 | `isError: true`, text starts `Error executing tool create_site: 1 validation error for create_siteArguments` and names `lat` ("less than or equal to 85"). The UI may also refuse the value before sending, because the schema says max 85 — that also passes. |
| 8 | create_site invalid: missing lat | only `lon` 91.9 | `isError: true`, text names `lat` and "Field required". The UI may block the call because `lat` is required — that also passes. |
| 9 | 401 without a token | Disconnect, delete the header row, connect | Fails. The Inspector treats the 401 as "OAuth needed": Network shows `POST /mcp` 401, then 404s for `/.well-known/oauth-protected-resource/mcp`, `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, `/.well-known/openid-configuration`, and `POST /register` 404. The card says "Failed" with `Dynamic Client Registration rejected (HTTP 404): {"error":{"code":"NOT_FOUND",...}}`. **That is the expected result** (AEOLUS has no OAuth server). Click the `POST /mcp` 401 entry: body `{"error":{"code":"NOT_AUTHENTICATED",...}}`. |
| 10 | 401 with a bad or expired token | Header value `Bearer not-a-token` (or a token older than 30 min) | Same "Failed" flow as #9; the `POST /mcp` 401 body has code `INVALID_TOKEN` (bad) or `TOKEN_EXPIRED` (expired). |
| 11 | get_site_resource by name (S7) | Needs the seeded sites (`docker compose exec api python -m app.cli seed-sites`). `site_name` `Cox's Bazar` (leave `site_id` empty) | Not an error. `{status: "ok", site_id, matched_reference: {code: "cox_bazar", distance_m: 0, ...}, weibull_a, weibull_k ≈ 2.15, mean_ws_ms ≈ 4.31, dominant_dir_deg, quarterly_mean_ws, monthly_std_ms, air_density, disclaimer: "demo screening data, not bankable"}` — the same values as Postman "Sites / Get Site Resource" for that id. |
| 12 | get_site_resource by code or id | `site_name` `cox_bazar`; then `site_id` = the id from #11 | Same result as #11 both times. |
| 13 | get_site_resource errors | `site_name` `Atlantis`; then both fields empty; then `site_id` `not-a-uuid` | `isError: true` each time: `SITE_NOT_FOUND: the user has no site named 'Atlantis'...`; `Invalid input: give exactly one of site_id or site_name...`; `Invalid input: site_id: Input should be a valid UUID (uuid_parsing)`. |

Put the header back (fresh token) after #9/#10 (before #11–#13).

**Clean-up after #5:** each successful `create_site` adds a site. Delete it with Postman
**Sites / Delete Site** (set `siteId` to the new id) or keep it.

## 5. Same checks from the CLI (scriptable)

The CLI prints the JSON result and sets an exit code: `0` success, `3` auth required (401/403),
`4` unreachable, `5` tool error (`isError: true`), `1` other. All commands below were run on
2026-12-09 against the local server with Inspector 2.18.0, except the `create_site` success
call (not run, to avoid creating data; covered by pytest).

Read the token first (section 2), then:

```powershell
$I = "@modelcontextprotocol/inspector"
$U = "http://localhost:8000/mcp"
$H = "Authorization: Bearer $env:AEOLUS_TOKEN"
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/list
```

Expected: JSON with `tools` holding the 4 tools (exit 0).

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name list_turbine_classes
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name list_sites
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name create_site --tool-arg lat=21.5 lon=91.9 "name=Inspector Test Site" count=4
```

Expected: `structuredContent.status` = `ok` (creates a site).

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name get_site_resource --tool-arg site_name=cox_bazar
```

Expected (S7, **not run with the Inspector CLI yet**; covered by pytest): `structuredContent`
with `status` `ok`, `mean_ws_ms` ≈ 4.31, `weibull_k` ≈ 2.15 (needs `seed-sites`). With
`--tool-arg site_name=Atlantis`: `isError: true` with `SITE_NOT_FOUND`, exit **5**.

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name create_site --tool-arg lat=21.5 lon=91.9 model=g99
```

Expected: result with `"isError": true` and the `unknown_turbine_class` text, then on stderr
`{"error":{"code":"tool_is_error",...}}`; exit **5**. Same for `--tool-arg lat=95 lon=91.9`
and `--tool-arg lon=91.9` (missing `lat`).

```powershell
npx $I --cli $U --transport http --method tools/list --stored-auth-only
```

No token: exit **3**, stderr `{"error":{"code":"auth_required","message":"Error POSTing to
endpoint: {\"error\":{\"code\":\"NOT_AUTHENTICATED\",...}}"}}`. Without
`--stored-auth-only` the CLI tries interactive OAuth instead (in a non-interactive shell it
stops with "Interactive OAuth requires a TTY..."), which hides the server's 401 body.

Other eras: add `--protocol-era auto` or `--protocol-era modern` to any command; both work.

For Render add `--connect-timeout 90000` (default 15000 ms) so a cold start does not time out.

## 6. Render (after deploy)

Same steps with the URL `https://<RENDER_SERVICE>.onrender.com/mcp` and a token from Login
against Render (switch Postman `baseUrl` to the Render URL; a local token does not work there
unless both use the same signing secret). Wake the service first: send **Health** and wait for
200, then connect.

## 7. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "Failed" + `Dynamic Client Registration rejected (HTTP 404)` | Server answered 401; the Inspector then tried OAuth, which AEOLUS does not offer | Read the `POST /mcp` 401 body in "Network" for the real reason (next rows). Add or refresh the `Authorization` header and reconnect. |
| 401 `NOT_AUTHENTICATED` | No `Authorization` header, or not in the form `Bearer <token>` | Add the header in "Custom Headers"; value must start with `Bearer ` |
| 401 `INVALID_TOKEN` | Garbage/partial token, a **refresh** token instead of the access token, a token from another server (local vs Render), or the user is inactive/deleted | Copy `accessToken` (not `refreshToken`) again after Login on the same server |
| 401 `TOKEN_EXPIRED` | The access token is older than 30 minutes | Postman Login again, replace the header value, reconnect |
| 500 / log line "Task group is not initialized" | The MCP session manager did not start (the app ran without its lifespan, or an old image) | `docker compose up --build`; check `docker compose logs api`. In tests, use the `client` fixture (it enters the lifespan). |
| Connection refused / CLI exit 4 | API not running, or wrong port/URL | `docker compose ps`; open `http://localhost:8000/health`; URL must end in `/mcp` |
| 404 or 307 on the URL | Path typo (`/mcp/`, `/api/v1/mcp`) | Use exactly `/mcp` |
| Header added but still 401 | Header changes apply on the **next** connect | Switch off and on again |
| CORS error in the browser console | Not expected with v2: its Node backend, not the browser, calls `/mcp`, so AEOLUS's CORS settings do not apply. A 403 from the Inspector itself means the UI was opened from a host it does not allow | Open the exact URL the launcher printed (`127.0.0.1:6274`, not another host name) |
| Inspector UI says unauthorized / asks for a token | The `MCP_INSPECTOR_API_TOKEN` query part was dropped | Re-open the full printed URL, or restart `npx` and use the new URL |
| Render: first connect times out, then works | Free plan sleeps when idle; the first request wakes it | Send Health first and wait; CLI: `--connect-timeout 90000` |
| Different tool list than expected | Old image or another branch running | `docker compose up --build`; check `git status` / branch |

## 8. What pytest already covers

`tests/test_mcp_inspector.py` replays the request sequence the Inspector sends in the
default "Legacy" era (initialize `2025-11-25` → `notifications/initialized` → `tools/list` →
`tools/call`) and checks that this guide contains no token or password. Run everything with:

```powershell
docker compose run --rm api pytest
```

> **Today the server lists 14 tools.** The seven site-design tools came later: see `../api/site-design.md`, section 9.

## 9. SB1 update (appended): 7 tools, three new

SB1 adds `estimate_yield`, `search_docs` and `rank_sites`. **The server now lists 7 tools.**
Rows 2 and 5 of the table in section 4 and the `tools/list` line in section 5 were written
when there were 4 tools; the numbers below replace them. Nothing above was changed.

Steps 1 to 4 (start the stack, get a fresh token, start the Inspector, add `aeolus-local` with
the `Authorization` header) are the same as in sections 1 to 3. The three new tools need no new
setup, except: `estimate_yield` needs the seeded sites (`docker compose exec api python -m
app.cli seed-sites`), and `search_docs` needs `GEMINI_API_KEY` and ingested docs
(`docker compose exec api python -m app.cli ingest-docs`).

### 9.1 Show the tool list (expected: 7 tools)

Web UI: connect `aeolus-local`, open the Tools tab. Expected: **7** tools: `list_sites`,
`list_turbine_classes`, `create_site`, `get_site_resource`, `estimate_yield`, `search_docs`,
`rank_sites`. CLI (read the token first, section 2):

```powershell
$I = "@modelcontextprotocol/inspector"
$U = "http://localhost:8000/mcp"
$H = "Authorization: Bearer $env:AEOLUS_TOKEN"
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/list
```

Expected: JSON with `tools` holding the 7 tools (exit 0). `estimate_yield`, `search_docs` and
`rank_sites` each have `readOnlyHint: true`, a title and a description, and no `ctx` argument.

### 9.2 Checklist (web UI), rows 14 and up

| # | Check | How | Expected |
|---|---|---|---|
| 14 | tools/list: 7 tools | Tools tab | Exactly **7** tools (names above). `estimate_yield`: optional strings `site_id`, `site_name`. `search_docs`: `query` required, `limit` optional (1 to 20, default 4). `rank_sites`: `sort_by` (a list of 5 values, default `physics_cf`) and `turbine_class_id` (default `g36`), both optional. All three `readOnlyHint: true`. |
| 15 | estimate_yield, Cox's Bazar | `site_name` `cox_bazar` | Not an error. `{status: "ok", physics, ml, extrapolating: false, disclaimer: "demo screening data, not bankable"}`. `physics` has `physics_aep_mwh` and `physics_cf` (same as Postman **Site Yield - Cox's Bazar**). `ml` has `corrected_aep_mwh`, `corrected_cf`, `factor`, `range_cf`, `model`, `caveat` (same as **Site Yield ML - Cox's Bazar**). Both are shown together. |
| 16 | estimate_yield, extrapolating | `site_name` `Sirajganj` | Same shape; `extrapolating` is **true** (also inside `ml`). |
| 17 | estimate_yield errors | `site_name` `Atlantis`; then both fields empty; then `site_id` `not-a-uuid` | `isError: true` each time: `SITE_NOT_FOUND: the user has no site named 'Atlantis'...`; `Invalid input: give exactly one of site_id or site_name...`; `Invalid input: site_id: Input should be a valid UUID (uuid_parsing)`. |
| 18 | search_docs | `query` `capacity factor`, `limit` 2 | `{status: "ok", query: "capacity factor", count: 2 at most, results: [{source, content, score}]}`, the same hits as Postman **Docs Search**. |
| 19 | search_docs unavailable | Run it with no `GEMINI_API_KEY` (or when Gemini is down or rate-limited) | `isError: true` with exactly `Error executing tool search_docs: RAG_UNAVAILABLE: Documentation search is not available right now. Try again later.` No provider name, no status code, no stack trace, no results. |
| 20 | search_docs blank query | `query` of three spaces | `isError: true`: `Invalid input: query: Query must not be blank. (value_error)`. The UI may also refuse an empty `query` because the schema says at least 1 character. |
| 21 | rank_sites default | No arguments | `{status: "ok", count: 10, sort_by: "physics_cf", turbine_class_id: "g36", sites: [...], model, caveat, disclaimer}`. Every site shows `physics_cf`, `physics_aep_mwh`, `corrected_cf`, `corrected_aep_mwh`, `range_cf` and `extrapolating`. Sirajganj is last and `extrapolating: true`. Same values as Postman **Pallab - features / Rank Bangladesh Reference Sites** (`GET /api/v1/reference-sites/rank`). |
| 22 | rank_sites by wind speed | `sort_by` `mean_ws_ms` | Highest **Hatiya Island** (about 5.08 m/s), lowest **Sirajganj** (about 3.75 m/s). |
| 23 | rank_sites errors | `turbine_class_id` `g99`; then `sort_by` `best` | `isError: true`: `TURBINE_CLASS_NOT_FOUND: Turbine class 'g99' does not exist.`; then a schema error naming `sort_by`. The UI may refuse `best` before sending, because the schema lists the allowed values; that also passes. |
| 24 | 401 without a token | As rows 9 and 10, then call any of the three tools | Cannot connect: `POST /mcp` answers 401 `NOT_AUTHENTICATED` (no header) or `INVALID_TOKEN`, so the tools never run. |

### 9.3 Same checks from the CLI

Use the `$I`, `$U` and `$H` variables from 9.1. Not run with the Inspector CLI yet (the Inspector
needs your login token); the same calls are covered by pytest in
`tests/test_mcp_yield_docs_rank.py`.

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name estimate_yield --tool-arg site_name=cox_bazar
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name estimate_yield --tool-arg site_name=Sirajganj
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name search_docs --tool-arg "query=capacity factor" limit=2
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name rank_sites
```

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name rank_sites --tool-arg sort_by=mean_ws_ms turbine_class_id=g36
```

Expected: each prints `structuredContent` with `status` `ok` (exit 0); `search_docs` instead
exits **5** with the generic `RAG_UNAVAILABLE` text when document search cannot run.
Error cases (exit **5**): `--tool-arg site_name=Atlantis` for `estimate_yield`,
`--tool-arg "query=   "` for `search_docs`, `--tool-arg turbine_class_id=g99` for `rank_sites`.

Postman: the matching requests are at the end of **Shadman - tests** (`MCP - List Tools - 7
Tools`, `MCP - Call estimate_yield - ...`, `MCP - Call search_docs - ...`, `MCP - Call
rank_sites - ...`). The older request `MCP - List Tools` still checks for 4 tools and will now
report that check as failed; use `MCP - List Tools - 7 Tools` instead.

## 10. Site design update (appended 2026-12-18): 14 tools, seven new

The AI site-design feature adds six tools to `http://localhost:8000/mcp`. **The server now lists
14 tools**: the 7 above plus `suggest_site_locations`, `check_location` (added 2026-12-24), `suggest_site_changes`,
`create_best_site`, `create_site_variant`, `merge_sites`, `propose_delete_site`. Earlier sections
were written for 4 and 7 tools; nothing above was changed.

Rules (the same as the chat assistant, `docs/api/site-design.md`):
- They never change or delete an existing site. `create_best_site`, `create_site_variant`
  ("edit" = a new copy with changes) and `merge_sites` make NEW sites marked `origin: assistant`;
  `create_site` from an MCP client is now marked `assistant` too.
- `propose_delete_site` only proposes, and only for sites the assistant made (a user or sample
  site gives `SITE_PROTECTED`). There is deliberately **no** tool to apply a proposal: the user
  applies it in the AEOLUS app or with `POST /api/v1/site-design/proposals/apply`.
- `suggest_site_locations`, `check_location` and `suggest_site_changes` are read-only.

Try (Inspector web UI, Tools tab, or CLI as in section 5):

```powershell
npx $I --cli $U --transport http --header $H --method tools/call --tool-name suggest_site_locations --tool-arg region=bay_of_bengal
npx $I --cli $U --transport http --header $H --method tools/call --tool-name create_best_site --tool-arg region=bay_of_bengal
npx $I --cli $U --transport http --header $H --method tools/call --tool-name propose_delete_site --tool-arg site_name=Teknaf
```

Expected: a ranked list with Hatiya Island first; a new site (`origin: assistant`) with its
physics and ML yield; and a tool error `SITE_PROTECTED` for Teknaf (a sample site).

Postman: the request `MCP - List Tools - 7 Tools` (end of **Shadman - tests**) is now named
`MCP - List Tools - 14 Tools` and checks all 13 names; section 9 refers to it by its old name.
