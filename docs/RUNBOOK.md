# AEOLUS runbook: test it, then deploy it

Order: **A. local test** (about 45 min) -> **B. deploy** (about 30 min) -> **C. post-deploy checks** -> **D. record proof for the form**.
Do not skip ahead: every step says what "Good" looks like. Stop at the first step that does not match and send me the exact output.

Commands are PowerShell (Windows + Docker Desktop). On Linux/macOS use `cp` for `Copy-Item`.
`<TOKEN>` = the `accessToken` from A4, `<SITE_ID>` = an `id` from A5.

Package layout: `backend/` (API, MCP servers, lakehouse, agents, `ml/`) and `frontend/` (static site).
Rules that hold everywhere: a failure is always an explicit typed error (never invented numbers); every result
carries "demo screening data, not bankable"; never commit `.env`.

---

## A. Local test

### A0. Prerequisites (once)
Docker Desktop running; Node 18+; for tests only: Python 3.12 + [uv](https://docs.astral.sh/uv/).
Free keys: Groq (https://console.groq.com) for AI features, Gemini (https://aistudio.google.com) for docs search.

```powershell
cd backend
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste the output as JWT_SECRET
```
Edit `.env`: `JWT_SECRET`, `POSTGRES_PASSWORD`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `GROQ_API_KEY`, `GEMINI_API_KEY`.
Keep `DATABASE_URL` empty for the local Docker database. Add `http://localhost:5500` to `CORS_ORIGINS`.

### A1. Start the backend (with the agent libraries)
```powershell
docker compose build --build-arg INSTALL_AGENTS=1 api worker
docker compose up -d
docker compose logs api --tail 30
```
Good: logs end with `Uvicorn running on http://0.0.0.0:8000`, no traceback. (`docker-compose.yml` sets `INSTALL_AGENTS=1`. With `INSTALL_AGENTS=0` everything
works except the 3 agent routes, which answer `503 AGENTS_UNAVAILABLE`: also correct.)

### A2. Health
```powershell
curl.exe -s http://localhost:8000/health
curl.exe -s http://localhost:8000/health/components
```
Good: `{"status":"ok","db":"ok","redis":"ok",...}` and `{"graph":"not_configured","lake":"ok"}`.

### A3. Admin and sites (once)
```powershell
docker compose exec api python -m app.cli create-admin
docker compose exec api python -m app.cli seed-sites
docker compose exec api python -m app.cli ingest-docs     # needs GEMINI_API_KEY; optional
```
Good: "Admin created", "Seed complete: 10 created", "10 markdown files".

### A4. Token
```powershell
curl.exe -s -X POST http://localhost:8000/api/v1/auth/login -H "Content-Type: application/json" `
  -d '{\"email\":\"YOU@EXAMPLE.COM\",\"password\":\"YOUR_PASSWORD\"}'
```
Good: JSON with `accessToken`. (Or http://localhost:8000/docs -> Authorize.)

### A5. Core API
```powershell
curl.exe -s http://localhost:8000/api/v1/sites -H "Authorization: Bearer <TOKEN>"
curl.exe -s http://localhost:8000/api/v1/sites/<SITE_ID>/yield -H "Authorization: Bearer <TOKEN>"
curl.exe -s http://localhost:8000/api/v1/sites/<SITE_ID>/yield/ml -H "Authorization: Bearer <TOKEN>"
curl.exe -s "http://localhost:8000/api/v1/sites/<SITE_ID>/financials?tariff_bdt_per_mwh=9000" -H "Authorization: Bearer <TOKEN>"
```
Good: 10 sites; yield has `physics_aep_mwh`; ml has `corrected_aep_mwh`; **financials** has `physics` and `ml` blocks
each with `lcoe_bdt_per_mwh`, `npv_bdt`, `irr` (number, or `null` plus `irr_note`), and `disclaimer`.
Bad inputs (`discount_rate=5`) must give `422`, not a result.

Advisor (needs Groq):
```powershell
curl.exe -s -X POST http://localhost:8000/api/v1/advisor -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"question\":\"Rank my sites and give the financial screening\"}'
```

Deep analysis (needs Groq; adds 2 LLM calls):
```powershell
curl.exe -s -X POST http://localhost:8000/api/v1/advisor -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"question\":\"Financial screening and peer comparison\",\"site_ids\":[\"<SITE_ID>\"],\"deep_analysis\":true}'
```
Good: `financial_insight` and `comparison_insight` each have `status` `ok` and a `text`; `facts` holds the 9-case sensitivity grid
(`base`, capex, tariff, discount rate, combined downside/upside) and the peers (10 Bangladesh, 30 international). A `status` of
`failed` with `AGENT_OUTPUT_INVALID` means a guard rejected the text (invented number or missing disclaimer): retry once.

### A6. Anomaly lab (simulated) and lakehouse
```powershell
curl.exe -s -X POST http://localhost:8000/api/v1/sites/<SITE_ID>/anomaly-lab -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"scenario\":\"spike\"}'
curl.exe -s "http://localhost:8000/api/v1/analytics/rank?state=BD&limit=3" -H "Authorization: Bearer <TOKEN>"
curl.exe -s "http://localhost:8000/api/v1/analytics/tables/reference_sites/compare?from=0&to=1" -H "Authorization: Bearer <TOKEN>"
curl.exe -s -X POST http://localhost:8000/api/v1/analytics/query -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"sql\":\"DROP TABLE reference_sites\"}'
```
Good: anomaly `simulated: true` with flagged hours; rank starts with `hatiya_island` (5.0761 m/s); compare 30 -> 40 rows,
`added_count` 10; the DROP returns `400 QUERY_NOT_ALLOWED`.

### A7. MCP servers (5)
```powershell
npx @modelcontextprotocol/inspector
```
Transport "Streamable HTTP", header `Authorization: Bearer <TOKEN>`, Connect, List Tools:

| URL | Tools |
|---|---|
| http://localhost:8000/mcp | 14 (7 + 7 site-design tools) |
| http://localhost:8000/mcp/graph | 4 |
| http://localhost:8000/mcp/lakehouse | 6 |
| http://localhost:8000/mcp/forecast | 2 |
| http://localhost:8000/mcp/finance | 3 |

Good: those counts; without the header each URL answers `401`. Try `finance_scenario` (`aep_mwh` 30000, `capacity_mw` 10)
and `lake_rank_sites` (`state` BD). IDE connection: `docs/MCP_CONNECT_ANTIGRAVITY.md`.

### A8. Forecast (needs internet)
```powershell
curl.exe -s "http://localhost:8000/api/v1/sites/<SITE_ID>/forecast?hours=24" -H "Authorization: Bearer <TOKEN>"
```
Good: `forecast_source` Open-Meteo and 24 points. If Open-Meteo is unreachable: an explicit error or `stale: true`.

### A9. Frontend screens (including the two new ones)
```powershell
cd ..\frontend
npm run dev          # http://localhost:5500
```
1. Sign in with the admin from A3. Create or open a saved site (the new screens need a site saved to the server).
2. Open the report viewer (the report rail button). The left menu now has **Analytics lab** and **AI agents**.
3. **Analytics lab** - Good:
   - status chips: database ok, redis ok, lakehouse ok, graph `not_configured` (grey, not an error);
   - "Server economics": change tariff/capex, press Recalculate -> LCOE, NPV and **IRR** for physics and ML (an IRR of
     "n/a" shows its reason);
   - lakehouse: Rank (hatiya_island first), "Show history and compare" (30 -> 40 rows), SQL box returns a table;
     replace the SQL with `DROP TABLE reference_sites` -> red box `QUERY_NOT_ALLOWED`;
   - anomaly lab: yellow "SIMULATED" banner, pick `spike`, Run -> chart with red dots on flagged hours plus precision/recall.
4. **AI agents** (needs Groq; the agent libraries for the last three panels) - Good:
   - Advisor workflow (LangGraph): tick "Deep analysis", Run advisor -> summary, a financial sensitivity table (9 cases, break-even
     tariff) and a peer table (Bangladesh and international), each with an `ok` chip; a red `AGENT_OUTPUT_INVALID` box is a guard working;
   - Handoff chat: "What is the yield of my site" -> chip `handled_by site_agent`; "Rank the BD reference sites" ->
     `analytics_agent`; tool chips show the real tool names; every answer ends with the disclaimer;
   - "Generate typed brief" -> table of numbers equal to A5;
   - "Explain with agent" -> text starts with "simulated".
5. Signed out, or a site not saved to the server: the screens show a clear "sign in / save the site" message, not an error.
An agent error box (e.g. `AGENTS_UNAVAILABLE`, `AGENT_OUTPUT_INVALID`) is the guard working, not a crash; retry once.

### A10. Agent frameworks via curl (needs Groq; same as A9 step 4)
```powershell
curl.exe -s -X POST http://localhost:8000/api/v1/agents/analyze -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"question\":\"Brief me on this site\",\"site_id\":\"<SITE_ID>\"}'
curl.exe -s -X POST http://localhost:8000/api/v1/chat/handoff -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"messages\":[{\"role\":\"user\",\"content\":\"What is the IRR and LCOE for Cox Bazar?\"}]}'
curl.exe -s -X POST http://localhost:8000/api/v1/anomaly-lab/explain -H "Authorization: Bearer <TOKEN>" `
  -H "Content-Type: application/json" -d '{\"site_id\":\"<SITE_ID>\",\"scenario\":\"spike\"}'
```
Good: `handled_by` is `finance_agent` for the IRR question (`site_agent`, `analytics_agent`, `docs_agent` for yield, ranking,
docs questions). **These were only tested with scripted fake models; this step is the first real-Groq run.** Tell me
which ones misbehave.

### A11. Neo4j (optional; the one part never run against a live server)
```powershell
docker compose --profile graph up -d neo4j
# .env: NEO4J_URI=bolt://neo4j:7687  NEO4J_USER=neo4j  NEO4J_PASSWORD=aeolus-local-dev
docker compose up -d --force-recreate api
docker compose exec api python -m app.cli load-graph
curl.exe -s http://localhost:8000/health/components
```
Good: "Graph load complete" and `"graph":"ok"`; then `graph_site_context` in the Inspector. If Neo4j returns an error,
send me the full message. Do not claim Neo4j on the form until this passes.

### A12. DSPy (offline, optional, slow)
```powershell
uv run --with dspy python scripts/optimize_summary.py --email YOU@EXAMPLE.COM
```
Good: prints held-out score BEFORE and AFTER. If `after > before` it writes `app/data/prompts/summary_optimized.json`
(then set `SUMMARY_PROMPT_FILE` to it). If it prints "No held-out improvement", do **not** claim DSPy on the form.

### A13. n8n
`docs/N8N_GUIDE.md` (about 15 min). Good: one Telegram message with the ranked list.

### A14. Backend tests (no keys needed)
```powershell
docker compose up -d db redis
uv sync --extra agents
uv run pytest -q
uv run ruff check app tests scripts
```
Good: all tests pass (over 1,000), ruff "All checks passed!". Tests use fake models and a throwaway database.

### A15. ML pipeline (separate from the API; optional)
```powershell
cd backend\ml\gen_ml
python -m venv .venv ; .venv\Scripts\activate
pip install -r requirements.txt
python run_assessment.py --status
```
Good: "4/9 components ready" (4 models). The other 5 are data files you hold (GEBCO, IBTrACS, climate indices, ERA5
parquet, training table). The saved models need scikit-learn 1.5 or 1.6 (pinned).

---

## B. Deploy

To update the site that is already online, follow `docs/HOSTING.md` at the top of the repository. The steps below are for a first deploy.

Targets: **Neon** (Postgres), **Render** (API + Redis), **Vercel** (frontend), optional **Neo4j Aura**.
The frontend already points at `https://aeolus-api.onrender.com/api/v1` when not on localhost, so name the Render service
`aeolus-api` (as `render.yaml` does) or change `HOSTED_API_BASE` in `frontend/js/api.js`.

### B1. Push to GitHub
Repo https://github.com/izaz-omne/Aeolus-AI, branch `feat/online-ready` (link form: https://github.com/izaz-omne/Aeolus-AI/tree/feat/online-ready). Never push to `dev`: see `docs/HOSTING.md`.
Put `backend/` and `frontend/` in the repo (or two repos). Check `git status` shows no `.env`, no `data/` files, no `*.pkl`.
(`.gitignore` already excludes them; the small Delta lakehouse in `backend/app/data/lake/` IS meant to be committed.)

### B2. Neon database
1. https://neon.tech -> new project, Postgres 16. Copy the connection string (`postgresql://...neon.tech/neondb?sslmode=require`).
2. In the Neon SQL editor run once: `CREATE EXTENSION IF NOT EXISTS postgis; CREATE EXTENSION IF NOT EXISTS vector;`
   (the migrations also try, but a managed role may need it done by hand).

### B3. Render API
1. Render -> New -> **Blueprint** -> pick the repo/branch; it reads `backend/render.yaml` (set Root Directory to `backend` if
   the repo holds both folders). It creates `aeolus-api` (Docker) and a Redis `aeolus-redis`.
2. Fill the prompts: `DATABASE_URL` (Neon string), `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `GROQ_API_KEY`, `GEMINI_API_KEY`,
   `CORS_ORIGINS` (your Vercel URL, e.g. `https://aeolusai.vercel.app`, no trailing slash, no `*`).
   `JWT_SECRET` is generated for you. Leave `NEO4J_*` empty unless you use Aura.
3. Agent libraries: do not switch them on in the free plan, it has too little memory (`docs/HOSTING.md`). With a bigger plan, add the environment variable `INSTALL_AGENTS=1` (Render passes environment variables to the Docker build as build arguments; the Dockerfile reads `ARG INSTALL_AGENTS`), then redeploy.
   Memory: the free instance has 512 MB; importing the three agent libraries adds about 90 MB at idle (measured 177 -> 263 MB
   without load). If Render reports out-of-memory, leave `INSTALL_AGENTS` unset: everything else keeps working and the
   three agent routes answer `503 AGENTS_UNAVAILABLE` (the screens show that message).
4. Deploy. The container runs `alembic upgrade head` on start. Good: deploy log `Uvicorn running`, health check green.
5. First-time data: Render -> Shell (or locally with `DATABASE_URL` pointing at Neon):
   `python -m app.cli seed-sites` then `python -m app.cli ingest-docs`. The admin is created automatically from
   `ADMIN_EMAIL`/`ADMIN_PASSWORD` on first start. Afterwards **delete `ADMIN_PASSWORD`** from the Render environment.
6. Free Render instances sleep after inactivity; the first request takes about 30-60 s (the frontend shows a "waking" notice).

### B4. Vercel frontend
1. Vercel -> New Project -> the repo, Root Directory `frontend`, Framework "Other", no build command, output directory `.`.
2. `vercel.json` already maps `/dashboard` to the app. Deploy, then copy the Vercel URL into Render's `CORS_ORIGINS`
   (redeploy the API). If your Render URL differs from the default, set `<meta name="aeolus-api-base" content="https://YOUR-API.onrender.com/api/v1">`
   in `index.html` and `AeolusAi.html`, or edit `HOSTED_API_BASE`.

### B5. Optional
- Neo4j Aura Free: create the instance, set `NEO4J_URI` (`neo4j+s://...`), `NEO4J_USER`, `NEO4J_PASSWORD` on Render, then
  `python -m app.cli load-graph` on your own computer with the hosted values (the free plan has no shell).
- n8n: point its HTTP nodes at the Render URL (`docs/N8N_GUIDE.md`).

---

## C. Post-deploy checks (against your live URLs)
Replace `http://localhost:8000` with your Render URL in A2, A4, A5, A6, A7, A8, A10, then in the browser on your Vercel URL do A9.
Extra checks:
```powershell
curl.exe -s -i https://YOUR-API.onrender.com/api/v1/sites                 # must be 401 without a token
curl.exe -s -i -X OPTIONS https://YOUR-API.onrender.com/api/v1/sites -H "Origin: https://YOUR-APP.vercel.app" -H "Access-Control-Request-Method: GET"
```
Good: 401; the OPTIONS reply carries `access-control-allow-origin: https://YOUR-APP.vercel.app`. Browser console shows no CORS errors.
Rollback: Render -> Deploys -> Rollback; Neon keeps point-in-time restore.

Troubleshooting:
| Symptom | Cause / fix |
|---|---|
| Container exits: JWT_SECRET | must be at least 32 characters |
| CORS error in browser | `CORS_ORIGINS` missing the exact Vercel origin |
| `extension "vector" is not available` | run the CREATE EXTENSION lines in B2 |
| 503 `AGENTS_UNAVAILABLE` | image built without `INSTALL_AGENTS=1` (or dropped for memory) |
| 503 `CHAT_UNAVAILABLE` | `GROQ_API_KEY` missing |
| 503 `LAKE_UNAVAILABLE` | `app/data/lake` not in the image: run `python scripts/build_lake.py` and commit it |
| 503 `GRAPH_UNAVAILABLE` | Neo4j not configured/reachable; expected until B5 |
| 502 `AGENT_OUTPUT_INVALID` | a guard rejected a model answer with an invented number; retry once |

---

## D. Before you submit
- Record: 2 agent handoffs, 1 failed-tool case, the MCP Inspector tool list for each of the 5 servers, the Analytics lab and
  AI agents screens, the n8n message, the lakehouse compare.
- Fill `docs/SUBMISSION_FORM_ANSWERS.md` and tick only what you saw working above (Neo4j: A11; DSPy: A12; n8n: A13;
  agent frameworks with real Groq: A10).
- Never claim: local LLM, semantic/contextual chunking, real SCADA, bankable results.
