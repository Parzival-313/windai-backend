# PLAN — Shadman (MCP server + Postman tests)

Read this file and `docs/PROGRESS_SHADMAN.md` at the start of **every** session. Each step
(S1–S9) runs in a fresh session with no memory: these two files are the memory.
Pallab has his own plan (`docs/PLAN_PALLAB.md`, `docs/PROGRESS_PALLAB.md`) — never edit those.

## Context

AEOLUS (WindAI): FastAPI + PostgreSQL/PostGIS + Redis + Celery backend (Python 3.12,
SQLAlchemy 2, Alembic, uv, Docker Compose), deployed on Render (free plan) with Neon Postgres.
Contest mini-submission, 60 hours total, zero-dollar budget.

- **Shadman** owns: the MCP server and the Postman tests.
- **Pallab** owns everything else and builds the REST features.

## Session rule

Each step runs in a fresh session. At the start of every session, read
`docs/PLAN_SHADMAN.md` and `docs/PROGRESS_SHADMAN.md` before doing anything.

## Standing rules (every step, forever)

1. Never read, print, edit, or commit `.env` or any secret. Never commit `data/raw/`.
2. No paid services. Keep runtime dependencies light (about 512 MB RAM on the server).
3. Shadman works only on branches named `mcp` or `postman` (or `mcp-<topic>`). He only edits:
   `app/mcp_server.py`, the `/mcp` mount and lifespan change in `app/main.py`,
   `docs/postman/*`, tests for MCP, `docs/MCP_CONNECT_ANTIGRAVITY.md`, and the MCP section of
   the team manual. For anything else, ask first. Never push to main and do not run
   `git push`; give him the commands instead (including merging `origin/main` into his branch
   before he opens a pull request).
4. Every step adds or updates tests and they must pass (`docker compose run --rm api pytest`).
   If the agent cannot run commands, it gives the exact commands and asks for the output.
5. **Postman is one shared collection.** Pallab and Shadman both edit the same two files,
   `docs/postman/postman_collection.json` and `docs/postman/postman_env.json`, each on their
   own git branch. Do not create a second collection or environment. Shadman's requests and
   tests go in the folder **"Shadman - tests"**; never edit, reformat, or reorder Pallab's
   folder (**"Pallab - features"**). Exception: the requests that existed before our work
   (Health, Authentication, Turbine Classes, Sites, Chat) may get token-saving scripts and test
   checks (step S1) — tell Pallab when that happens. Before editing Postman files, run
   `git fetch origin` and merge `origin/main` into the branch. Keep the JSON formatting
   identical (2-space indent, no key reordering, non-ASCII kept as is, trailing newline).
   Every request gets test scripts (status check plus field checks). Never hardcode tokens or
   passwords.
6. If something is unknown, ask before building. Do not guess field names or library APIs.
   Check the installed `mcp` SDK's README/docs for version-specific calls.
7. One step at a time. Update `docs/PROGRESS_SHADMAN.md` at the end of every step.
8. The MCP server must work with **any** standard MCP client (Pallab connects from
   Antigravity). Standard Streamable HTTP server at `/mcp`. Nothing client-specific.

Also from `CLAUDE.md`: never switch git branches; commit only when asked; never commit `.env`,
datasets, PDFs or model binaries; do not invent results (missing data → explicit
`not_available` with a reason).

## Project facts

- API base `/api/v1`, Bearer JWT (access token 30 min, refresh 7 days).
- Existing endpoints: auth (login, refresh, logout, change-password, me), turbine-classes (and
  power-curve), sites (CRUD, turbines, layout), chat (Groq, streamed), health.
- Admin user: `docker compose exec api python -m app.cli create-admin`; sample data:
  `docker compose exec api python -m app.cli seed-sites`.
- Postman files: `docs/postman/postman_collection.json`, `docs/postman/postman_env.json`.
- Pallab's build order: reference-sites and resource endpoints (~hour 8), physics yield and
  ML-corrected yield (~hour 16), site-aware chat, AI summary (~hour 30), RAG with a
  `search_docs` service (~hour 38).

### Contract for Pallab's endpoints (write tests from this; they fail until shipped)

| Endpoint | Response |
|---|---|
| `GET /reference-sites` | list of `code, name, state, lat, lon, capacity_mw, n_turbines, source, is_labelled` (40 entries, 30 labelled) |
| `GET /sites/{id}/resource` | `matched_reference{code,distance_m}, weibull_a, weibull_k, mean_ws_ms, dominant_dir_deg, quarterly_mean_ws, monthly_std_ms, air_density, disclaimer` (cox_bazar: mean ≈ 4.31, k ≈ 2.15) |
| `GET /sites/{id}/yield` | `physics_aep_mwh, physics_cf, n_turbines, rated_power_kw, disclaimer` |
| `GET /sites/{id}/yield/ml` | `physics_cf, corrected_cf, factor, range_cf, extrapolating, model{trained_on, loo_mae_cf, physics_mae_cf}, disclaimer` (corrected_cf > physics_cf; sirajganj `extrapolating` is true) |
| `POST /sites/{id}/summary` body `{language: en\|bn}` | `summary, model_used` |
| `GET /docs/search?q=` | results of `source, content, score` |
| `POST /chat` | streamed |

The shipped code wins over this table when they differ: check the real schema first and
record the difference in the progress file (see "Decisions and findings" there).

### MCP facts

- Use `FastMCP` from the official `mcp` Python SDK (`uv add mcp`).
- FastAPI does not start a mounted app's own lifespan: run the SDK's session manager inside the
  existing FastAPI lifespan (e.g. an `AsyncExitStack` around the existing startup code; the app
  runs Alembic migrations at startup — do not remove that). Mount the streamable HTTP app at
  `/mcp`, with FastMCP created so the final URL is exactly `/mcp`.
- "Task group is not initialized" → the session manager is not running.
- A mounted app does not use FastAPI dependencies: protect `/mcp` with a small ASGI middleware
  that verifies the same JWT as the REST API and returns 401 otherwise.
- Tool descriptions must clearly say when to use each tool.
- Tools: `list_sites`, `list_turbine_classes`, `create_site` (with validation),
  `get_site_resource`, `estimate_yield` (returns physics and ML values plus the caveat that the
  ML value is an upper-range scenario learned from US sites on a small demo dataset),
  `search_docs`, and `rank_sites` if Pallab ships it. Tools call the existing service
  functions, not HTTP.
- Test clients: MCP Inspector first (`npx @modelcontextprotocol/inspector`, Streamable HTTP,
  `http://localhost:8000/mcp`, header `Authorization: Bearer <token>`). Antigravity is the real
  client (Pallab sets it up): config file `.agents/mcp_config.json` in the workspace (or the
  global one) with `serverUrl` and optional `headers`. Follow Antigravity's MCP documentation
  for the exact layout.

## Step list (in order, one per session)

- **S1** Plan/progress files; Postman: token auto-save on Login and Refresh, status and field
  checks on all existing requests.
- **S2** MCP skeleton: `app/mcp_server.py` with `list_sites`; mount at `/mcp` with the lifespan
  fix.
- **S3** JWT middleware on `/mcp`; tests for 401 and success.
- **S4** Tools `list_turbine_classes` and `create_site`.
- **S5** MCP Inspector test guide (instructions for Shadman, no secrets in files).
- **S5b** `docs/MCP_CONNECT_ANTIGRAVITY.md` for Pallab: server URL (local and Render), how to
  get a fresh token (login endpoint, tokens last 30 minutes), a config block with a placeholder
  token, and 3 test prompts ("list the sites", "show the resource for cox_bazar", "estimate the
  yield for cox_bazar").
- **S6** Postman tests for Pallab's endpoints from the contract (including negative tests: no
  token 401, unknown site 404, bad input 422) and chat/summary checks; a fixed 5-question test
  sheet in `docs/postman/`.
- **S7** Tools `get_site_resource` and `estimate_yield` (once Pallab's services exist; if not
  merged yet, say so and wait).
- **S8** Tools `search_docs` and `rank_sites` (once Pallab's services exist).
- **S9** Live run notes (wake Render first, switch `baseUrl`), MCP section for the team manual,
  final export of the collection and environment.

## Manual tasks only Shadman can do

Running Docker, running Postman and MCP Inspector, pushing branches, opening pull requests,
getting fresh tokens, telling Pallab when the MCP branch is merged.

## Final message format for every step

1. What was done and which files changed.
2. What Shadman must run or check manually, with exact commands.
3. What could not be verified or was assumed.
4. A section titled **NEXT PROMPT** with, inside one code block, a complete ready-to-paste
   prompt for the next step. It restates the session rule and the standing rules in full
   (including the shared-Postman rule), names the step, tells the agent to read
   `docs/PLAN_SHADMAN.md` and `docs/PROGRESS_SHADMAN.md` first, requires updating the progress
   file and the shared Postman collection and environment, and requires the same final-message
   format including another NEXT PROMPT, so the chain continues until S9.
