# AEOLUS (WindAI) Blueprint v2: final scope

**Status:** FINAL. This file replaces `AEOLUS_AI_EXPANSION_BLUEPRINT.md`. Put one identical copy at `docs/AEOLUS_BLUEPRINT_V2.md` in BOTH repos (backend and frontend). If the old blueprint is still in `docs/`, ignore it; where the two disagree, this file wins.
**Written:** 2026-12-15. **Code freeze:** 2026-12-23. **Contest demo (in person, venue PCs, internet available):** 2026-12-26.
**Budget:** $0. No paid services, no new Render service, no heavy server libraries.

---

## 0. How an agent must use this file

1. Read this file, then the repo's `docs/PLAN_*.md` and `docs/PROGRESS_*.md`, then inspect the real code before editing anything.
2. Anything marked **(unverified)** was not checked against the real repo. Check it, or ask. Never invent a path, field name, route or library call.
3. This file fixes the scope. Do not add, drop or reorder steps. If a step cannot be done as written, stop and report the gap.
4. The standing rules in the prompt always win over anything convenient in this file.

---

## 1. What AEOLUS is (baseline, treat as true)

AEOLUS (also called WindAI) is a browser-based wind-farm screening tool and 3D digital twin for Bangladesh. Every output is **screening-level demo data, not bankable**.

**Backend:** FastAPI (Python 3.12), PostgreSQL 16 on Neon (PostGIS, pgvector), SQLAlchemy 2, Alembic, Redis on Render, Docker Compose, uv, ruff, pytest (about 495 tests). Own JWT auth (access 30 min, refresh 7 days). Celery is installed but no worker is deployed: do not design anything that needs one. Hosted on Render free (about 512 MB RAM, sleeps after 15 idle minutes, cold start up to 2 minutes).

**Existing capabilities (do not rebuild):** sites and turbine classes (power curves), layout generation, 10 seeded Bangladesh reference sites, site resource, physics yield (`app/physics/aep.py`), ML-corrected yield (small linear correction in plain Python), ranking, a non-mutating what-if endpoint, Groq chat with 7 tools (up to 4 rounds, streaming, model fallback through `GROQ_MODELS`), RAG (9 docs, 30 chunks, Gemini 768-d embeddings, pgvector), English/Bangla summaries, an MCP server at `/mcp` (FastMCP, JWT, 4 tools).

**Data limits that must stay visible:**
- 40-row table: 30 US farms with measured output, 10 Bangladesh rows that are physics-only. Bangladesh rows are never training labels.
- The ML correction multiplies Bangladesh output by about 2.2 to 3.7. It is an **upper-range scenario, not a prediction**. Sirajganj is below the training range and is flagged `extrapolating`.
- No wake model, no SCADA data, no blade images, no real cost or tariff data.

**Frontend:** separate repo, plain static HTML/CSS/JS on Vercel, no framework. `js/api.js` is the API client (token storage, refresh, wake banner). Features live in `js/features/*.js`. Dashboard is `/dashboard`. The public landing page at `/` is **already built, frontend-only and fully canned (no backend calls). Do not touch it and do not claim it is AI-backed.**

**Casing:** the API mixes casing (login uses camelCase, most screening endpoints use snake_case). Follow the real responses and `/openapi.json`.

---

## 2. Timeline

| Date | Pallab | Shadman |
|---|---|---|
| Dec 15 | Step 0 plan files. PB1 (advisor + Technical node) | Step 0 plan file. SB1 (3 MCP tools) |
| Dec 16 | PB2 (Financial node), PB3 (Reporting node) | SF1 (hide P50/P75/P90) |
| Dec 17 | PB4 (wind forecast). PF1 (advisor panel + PDF report) | SF2 (what-if presets) |
| Dec 18 | n8n to Telegram (local). PF2 (forecast panel) | Review and manual testing |
| Dec 19 | Deploy, live checks, Render memory check | Review and manual testing |
| Dec 20 | Soft target: everything built | Same |
| Dec 21 to 22 | Optional items only if Pallab says so (section 11) | Same |
| **Dec 23** | **CODE FREEZE** (fixes for release-blocking bugs only) | |
| Dec 24 to 25 | Two timed rehearsals, backup screen recording, wake Render 2 minutes early | Same |
| Dec 26 | Physical demo | Physical demo |

Dates are targets. Order matters more than dates: backend first, then frontend.

---

## 3. Final scope

### 3.1 Steps

| ID | Owner | Repo | What |
|---|---|---|---|
| PB1 | Pallab | Backend | LangGraph advisor endpoint with the **Technical node** |
| PB2 | Pallab | Backend | **Financial node** (LCOE and NPV in BDT) |
| PB3 | Pallab | Backend | **Reporting node** (structured report block + bilingual narrative) |
| PB4 | Pallab | Backend | Wind forecast (Open-Meteo) |
| PF1 | Pallab | Frontend | Advisor panel with execution trace, financial results, and **Download report (PDF)** button |
| PF2 | Pallab | Frontend | Forecast panel |
| N8N | Pallab | Local (no repo code) | n8n workflow to Telegram. See `N8N_GUIDE.md` |
| SB1 | Shadman | Backend | 3 MCP tools: `estimate_yield`, `search_docs`, `rank_sites` |
| SF1 | Shadman | Frontend | Hide the "Not calculated" P50/P75/P90 lines in the report view |
| SF2 | Shadman | Frontend | What-if presets, only for parameters the existing endpoint supports |

Backend steps come before frontend steps. PF1 needs PB1 to PB3 working. PF2 needs PB4.

### 3.2 Not in scope (do not build, do not claim)

- Public contact assistant, contact form backend, admin inbox (the landing page stays canned).
- Climate Risk agent and Research agent (no data).
- Blade-defect vision, real predictive maintenance, maintenance scheduling, DSCR.
- Separate "agents" or a separate orchestrator service. The LangGraph graph is the orchestrator.
- Any new server, database engine, vector store, queue worker or paid service.

### 3.3 Optional (only if time remains, and only after Pallab says all steps are done and asks for them)

OPT1 layout optimizer, OPT2 IRR, OPT3 simulated anomaly lab. Short specs are in section 11. **Do not start any of them unless Pallab explicitly names it.**

---

## 4. The LangGraph advisor (PB1, PB2, PB3)

### 4.1 Purpose

One new endpoint, **beside** the existing chat (the existing `/chat` and `/chat/stream` are not changed). It answers questions such as "compare Cox's Bazar and Teknaf and tell me which is financially better" by running a fixed graph of real service calls and then explaining only the numbers it fetched or calculated.

Proposed path: `POST /api/v1/advisor` **(unverified: take the real prefix and style from the live `/openapi.json`)**. JWT-protected like the other screening endpoints. Reuse the existing rate limiter (the chat limit is about 20 requests a minute).

### 4.2 Graph

```
START
  1. understand   LLM call #1 (or skipped when site_ids are given): pick sites, language, intent
  2. technical    plain code: resource, physics yield, ML yield, extrapolating flag, via EXISTING services
  3. financial    plain code: LCOE and NPV for physics AEP AND ML AEP   (added in PB2)
  4. compare      plain code: rank / compare the sites on the calculated numbers
  5. report       LLM call #2: write the answer from the numbers only; code builds the report sections (PB3)
END
```

Rules:
- **At most 2 LLM calls per request**, through the existing Groq client and its model fallback. No new LLM provider path.
- The LLM never calculates, converts or invents a number. It only chooses sites (step 1) and explains (step 5).
- Steps 2 to 4 are ordinary Python functions that call existing service functions. No new physics, no new model, no duplicate yield code.
- Step 5 receives only structured results. If a step failed, the answer says so and does not fill the gap.
- Maximum sites per request is bounded (propose 5; confirm in the plan).
- Follow the **installed** `langgraph` version's documentation, not memory. If using LangChain model wrappers would add dependencies, call the existing Groq client inside plain Python nodes instead.

### 4.3 Proposed request and response (all proposed: verify casing and names against the repo, then record the final contract)

Request:
```json
{
  "question": "string, required, length-bounded",
  "site_ids": ["optional uuid list; if absent the LLM picks from the question"],
  "language": "en | bn (optional)",
  "assumptions": { "optional financial overrides, validated, see 4.6" }
}
```

Response:
```json
{
  "answer": "final explanation",
  "language": "en",
  "sites": [{
    "site_id": "uuid", "name": "string", "extrapolating": false,
    "technical": {
      "resource": {"mean_ws_ms": 0, "weibull_k": 0, "weibull_a": 0},
      "physics": {"aep_mwh": 0, "capacity_factor": 0},
      "ml": {"aep_mwh": 0, "capacity_factor": 0, "correction_factor": 0}
    },
    "financial": {
      "physics": {"lcoe_bdt_per_mwh": 0, "npv_bdt": 0},
      "ml": {"lcoe_bdt_per_mwh": 0, "npv_bdt": 0},
      "assumptions": {}
    }
  }],
  "ranking": [],
  "report": {"sections": []},
  "actions": [{"name": "technical.physics_yield", "kind": "service", "status": "completed", "summary": "short", "duration_ms": 0}],
  "sources": [],
  "disclaimer": "demo screening data, not bankable"
}
```

- `actions` lists **only calls that really happened**, with status `completed`, `failed` or `skipped`. Never invent an entry.
- Physics and ML values always appear together. The `extrapolating` flag is always present. The disclaimer is always present.
- The response never contains secrets, stack traces or internal prompts.
- Errors use the repo's existing error format. A failed node returns partial results plus a failed action, not a 500, where that is safe.

### 4.4 Technical node (PB1)

Wraps the existing services. **Wind Resource is folded into this node** (it is the same resource call). It must call the same functions the existing endpoints use for: site resource, physics yield, ML yield (with its `extrapolating` flag), and ranking. Find them by tracing `/sites/{id}/resource`, `/yield`, `/yield/ml` and `/reference-sites/rank`. The advisor does not call its own HTTP endpoints; it calls the service functions.

### 4.5 Memory gate and logging (PB1)

- Measured on Pallab's laptop: importing `langgraph.graph` adds **62 MB** (before 20 MB, after 82 MB), under the 80 MB limit. This is a laptop import measurement, not a Render measurement.
- Render's free plan does not show used memory. So PB1 also adds **one log line at startup and one after the first advisor call** reporting the process memory using only the Python standard library (for example `resource` or `/proc/self/status` on Linux; verify what works). Pallab reads it in Render's logs after deploy.
- Ask before adding any dependency other than `langgraph` (and what it brings in).

### 4.6 Financial node (PB2)

Plain Python, new module, **no new dependency**. Calculates for BOTH the physics AEP and the ML AEP, always side by side, in **BDT**.

**Inputs** (all in one editable assumptions object, loaded from a data file such as `app/data/financial_assumptions.json` **(unverified path)**, overridable per request within validated bounds):

| Input | Unit |
|---|---|
| capex_bdt_per_mw | BDT per MW installed |
| fixed_opex_bdt_per_mw_year | BDT per MW per year |
| variable_opex_bdt_per_mwh | BDT per MWh (may be 0) |
| tariff_bdt_per_mwh | BDT per MWh sold |
| discount_rate | fraction per year, 0 to 1 |
| project_life_years | integer, 1 to 40 |
| degradation_per_year | fraction per year, 0 to 0.05 |
| capacity_mw | MW; derive from the site's turbines or turbine class rating, **verify how the existing yield code gets capacity** |

**No real Bangladesh cost data exists in this project. The agent must NOT invent defaults silently.** It proposes placeholder defaults, labels every one `"illustrative assumption, not Bangladesh market data"`, lists them for Pallab, and **waits for approval before using them**. Approved values are recorded in `docs/FINANCIAL_ASSUMPTIONS.md`. Every financial response echoes the assumptions used.

**Formulas** (put these in the plan file and in code comments):

```
E_t      = AEP_mwh * (1 - degradation)^(t - 1)                    for t = 1..N
Capex    = capex_bdt_per_mw * capacity_mw                         at t = 0
Opex_t   = fixed_opex_bdt_per_mw_year * capacity_mw + variable_opex_bdt_per_mwh * E_t
Revenue_t = tariff_bdt_per_mwh * E_t

NPV  = - Capex + sum_{t=1..N} (Revenue_t - Opex_t) / (1 + r)^t
LCOE = ( Capex + sum_{t=1..N} Opex_t / (1 + r)^t ) / ( sum_{t=1..N} E_t / (1 + r)^t )
```

Edge cases: if AEP is 0 or negative, LCOE is `null` with a stated reason (never divide by zero); handle `r = 0` correctly; use floating point carefully and test against a hand-calculated example. **IRR is not included** (optional item OPT2). **DSCR is not built.**

Labelling: financial results are screening illustrations built on placeholder assumptions. The ML-based figures for Bangladesh sites are an upper-range scenario; say so wherever they appear.

### 4.7 Reporting node (PB3)

- Code builds `report.sections` (structured, from real numbers): site overview, wind resource, physics vs ML yield with the extrapolating flag, financial results with assumptions, forecast (only if PB4 data was fetched in the same request, otherwise omitted), data sources, limitations, disclaimer.
- The LLM (call #2) writes the narrative from those sections only, in English or Bangla, reusing the existing language handling and summary helpers where possible.
- The existing summary endpoint and report view are **not changed or replaced**. The Reporting node adds a `report` block to the advisor response; the frontend (PF1) renders it, and prints it via the browser.
- Sections appear only when their data exists. No empty or invented P50/P75/P90.

---

## 5. Wind forecast (PB4)

Free Open-Meteo hourly forecast (confirm the current API, variables, wind-speed height and terms from its own docs before coding) converted to expected generation with the **existing** power curve. It is an external weather forecast, not a trained AEOLUS forecast model.

- Route (proposed, unverified): `GET` or `POST` under the site, for example `/api/v1/sites/{id}/forecast?hours=24|48|72`. Follow the real router style.
- Load site coordinates and the turbine class power curve; **verify the coordinate fields and units**. Missing coordinates or power curve returns an actionable error, never fabricated values.
- Do not silently convert wind speed between heights. If a height adjustment is needed, document the assumption and return it in the response.
- Short external timeout (a few seconds). Cache in Redis by location, variables and window. If the provider fails, serve a stale cache with its timestamp and a stale flag; never label stale data as live.
- Response (proposed): `site_id`, `forecast_source`, `generated_at`, `forecast_hours`, `wind_height_m`, `assumptions`, `series[]` (timestamp, wind speed, direction, estimated power, interval energy), `total_estimated_energy_kwh`, `estimated_capacity_factor` only when rated capacity is known, `stale`, `disclaimer`.
- Tests use a **mocked provider**; ordinary tests never call the live API.
- Not wired into the advisor in v1. The advisor and the forecast stay independent so one cannot break the other.

---

## 6. MCP tools (SB1)

The MCP server (`app/mcp_server.py`, FastMCP, `/mcp`, JWT, 4 tools: `list_sites`, `list_turbine_classes`, `create_site`, `get_site_resource`) gets three more tools: `estimate_yield`, `search_docs`, `rank_sites`.

- Each tool calls the **existing service function**; no new logic and no new dependency.
- JWT protection stays. `/mcp` without a token must still return 401.
- Follow the pattern of the existing four tools exactly (naming, docstrings, input validation, error handling).
- Results keep the disclaimer and show physics and ML together where yield is returned.
- Tests added. Docs and Postman updated (section 9).

---

## 7. Frontend steps

**PF1 (Pallab).** Advisor panel in the dashboard, using `js/api.js` and a new file in `js/features/`.
- A question box and site selection (reuse the existing site selector where possible).
- Execution trace list built from `actions`: pending while waiting, then completed, failed or skipped. It must reflect the real response only.
- Technical results with physics and ML side by side and the `EXTRAPOLATING` badge; financial results (LCOE, NPV in BDT) for both, with the assumptions shown and the label "illustrative assumption, not Bangladesh market data".
- The answer text, and the disclaimer always visible.
- **Download report (PDF) button**: opens the browser print dialog with a clean print stylesheet (Save as PDF). No new library. Extend the existing report view with the advisor's `report.sections` when an advisor result exists; the existing report keeps working without one.
- Render text with `textContent` or the existing safe rendering; never inject model output as HTML.
- Handle waking server, rate limit (429), 401 refresh (existing client), no data and error states. No retry loops.

**PF2 (Pallab).** Forecast panel: 24/48/72-hour control, wind speed and generation charts (units labelled), total expected energy, source and generated-at time, stale flag, assumptions popover, loading and error states. Selecting another site reloads the forecast. Uses the same charting approach as the existing dashboard (inspect first; add no framework).

**SF1 (Shadman).** Hide the "Not calculated" P50/P75/P90 lines in the report view. Lines show only when a real value exists. Nothing else changes.

**SF2 (Shadman).** What-if presets: one-click presets only for parameters the existing non-mutating what-if endpoint really supports (read its schema from `/openapi.json` and the current frontend caller). Show baseline vs scenario. Never show a control for something the backend does not calculate. The disclaimer stays.

---

## 8. n8n workflow (Pallab, local, no repo code)

Runs locally in Docker, calls the **live** API, sends a result to Telegram. Full steps are in `N8N_GUIDE.md`. It is described honestly as a local workflow that calls the live API. The Telegram message carries the physics and ML values side by side and the disclaimer "demo screening data, not bankable".

---

## 9. Postman rule (applies to every step that touches an endpoint)

Any step that **creates, changes or completes** an endpoint (or an MCP tool that can be tested through Postman) must, in the same step:
1. Add or update entries in `docs/postman/postman_collection.json` and, if needed, `docs/postman/postman_env.json`.
2. Keep new entries in a clearly named folder: advisor and forecast go in "Pallab - features"; MCP tool entries follow the pattern of the existing MCP entries and the "Shadman - tests" folder.
3. Give each new request a working example body and, where possible, a test script that checks status and key fields.
4. **Never edit, rename, reorder or delete existing requests or folders.** Append only.
5. For MCP tools also update `docs/postman/TEST_SHEET.md` and `docs/postman/MCP_INSPECTOR_GUIDE.md` following their existing format.

A step is **not done** until its Postman update is done. Frontend-only steps have no Postman work.

Also record each new or changed endpoint's final contract (verified from the running app's `/openapi.json`) in `docs/API_CONTRACT_EXPANSION.md` in the backend repo. Pallab copies that file into the frontend repo's `docs/backend/` before frontend steps.

---

## 10. Security and free-tier rules (carried over from the old blueprint)

- New advisor and forecast routes require the existing Bearer authentication. No public route is added.
- Never put API keys, tokens or credentials in frontend files, Postman files, docs or git. Postman variables for secrets stay empty.
- Do not log full user questions with personal data or any token.
- CORS stays restricted to the production origin; no wildcard.
- Generic error messages to clients; details only in server logs.
- Bound every request: question length, number of sites, forecast hours, tokens, tool rounds, runtime. External HTTP calls have short timeouts.
- Use Redis only for what the project already uses it for (rate limits, caching).
- Do not add heavy libraries (torch, scikit-learn, pandas). Ask before adding any dependency.
- Use Groq only to choose sites and explain. Never for calculations, unit conversion or deterministic comparison.
- Test with mocked Groq and mocked Open-Meteo. Normal tests never spend live tokens or call live APIs.

---

## 11. Optional items (only if Pallab names them after the main scope is done)

**OPT1 Layout optimizer.** Bounded deterministic candidate search over the existing layout generator, scored with existing physics, preview only (never saves). First verify whether the site model has a real boundary polygon and whether a validated wake model with rotor diameter and thrust data exists. If not, optimize geometric spacing only and **do not claim energy gain or wake-loss reduction**. Fixed seed, fixed candidate limit and runtime budget.

**OPT2 IRR.** Add IRR to the Financial node using pure Python (bisection or Newton with safe bounds), returning `null` when no sign change exists. Same placeholder-assumption rules.

**OPT3 Simulated anomaly lab.** Reproducible simulated telemetry with injected anomalies and a median/MAD detector, fixed seed, every record and chart permanently labelled **SIMULATED DEMO DATA**. No remaining-useful-life or failure-probability claims.

---

## 12. Honest labels (forms, slides, speech)

**Say:** "LangGraph workflow with Technical, Financial and Reporting nodes"; "n8n workflow running locally and calling the live API"; "MCP server with 7 tools" (only after SB1 is merged and checked); "frontend-only landing page".
**Do not say:** "multi-agent system", "four ML models", "financial engine", "bankable", "real-time forecast model of our own", "AI-powered contact assistant".
Anything not built, deployed and demonstrable is described as planned.

---

## 13. Demo path (Dec 26)

Open dashboard (Render woken 2 minutes early) -> sign in -> pick Cox's Bazar -> physics vs ML side by side, then Sirajganj with its `EXTRAPOLATING` badge -> forecast panel -> ask the advisor to compare two sites and watch the execution trace -> read the LCOE and NPV with their assumption labels -> Download report (PDF) -> what-if preset -> show the MCP tools from an MCP client -> show the n8n run and the Telegram message. Avoid rapid chat questions (about 20 per minute limit). Keep a backup screen recording.

---

## 14. Completion checklist

**Backend:** ruff clean; pytest passes; new tests for every change; Alembic unchanged unless a step says otherwise; advisor tests with mocked Groq prove at most 2 LLM calls and honest `actions`; financial tests match a hand-calculated example; forecast tests with a mocked provider; MCP tests prove 401 without a token and 7 tools listed; Postman updated; `docs/API_CONTRACT_EXPANSION.md` current.
**Frontend:** `node --check` passes for every JS file; `/dashboard` still loads and refreshes; existing report still works; disclaimer always visible; physics and ML always together; extrapolating badge shown; no secrets; manual browser check done on the live site.
**Deployment:** memory log line read in Render logs after the first advisor call; `/health` 200; login; sites list returns exactly the 10 seeded Bangladesh sites; chat stream still works; `/mcp` without a token returns 401.
