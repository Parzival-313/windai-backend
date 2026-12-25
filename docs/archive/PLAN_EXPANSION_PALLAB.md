# AEOLUS (WindAI) — Pallab Backend Expansion Plan

- **Repo:** `windai-backend` (FastAPI Python 3.12 backend)
- **Owner:** Pallab
- **Source of truth:** `docs/AEOLUS_BLUEPRINT_V2.md` (FINAL, written 2026-12-15; replaces `AEOLUS_AI_EXPANSION_BLUEPRINT.md`)
- **Progress tracker:** `docs/PROGRESS_EXPANSION_PALLAB.md`
- **Historical context only (do not edit):** `docs/PLAN_PALLAB.md`, `docs/PROGRESS_PALLAB.md`, `docs/PLAN_SHADMAN.md`, `docs/PROGRESS_SHADMAN.md`

---

## Fixed Step List (in execution order)

1. **PB1: LangGraph advisor with the Technical node** (`feat/advisor-technical`)
2. **PB2: Financial node** (`feat/advisor-financial`)
3. **PB3: Reporting node** (`feat/advisor-reporting`)
4. **PB4: Wind forecast** (`feat/wind-forecast`)

### Common Rules Across PB1–PB4
- Read the named sections of `docs/AEOLUS_BLUEPRINT_V2.md` before starting each step.
- Reuse existing `app/services/*` functions; do not duplicate physics, ML, resource, or ranking code.
- Update `docs/postman/postman_collection.json` (append-only inside folder `"Pallab - features"`, LF line endings ending with `}\n`, no secrets) and update `docs/postman/postman_env.json` only if needed (never reorder existing keys).
- Record each new or changed endpoint's final verified contract from the running app's `/openapi.json` in `docs/API_CONTRACT_EXPANSION.md`.
- Mock Groq and Open-Meteo in all tests; never spend live tokens or call live external APIs in tests.
- Every response showing yield, ML, summary, ranking, financial, or advisor results must show physics and ML values together, carry `"disclaimer": "demo screening data, not bankable"`, and surface the `extrapolating` flag.
- Budget is $0 and Render free tier is ~512 MB RAM: no heavy server libraries (`torch`, `scikit-learn`, `pandas`). Ask before adding any dependency.

---

## Facts Found by Inspection

Verified directly against the current repository (`docs/expansion-plan-pallab-backend` branched from `main` at `9a26552`) and `create_app().openapi()`:

- **Runtime & Dependencies (`pyproject.toml`, `.venv`):**
  - Python `3.12.16` (`requires-python = ">=3.12,<3.13"`), managed with `uv`.
  - Installed runtime packages include: `fastapi>=0.115`, `uvicorn[standard]>=0.32`, `pydantic>=2.9`, `pydantic-settings>=2.7`, `sqlalchemy>=2.0.36`, `psycopg[binary]>=3.2`, `alembic>=1.14`, `geoalchemy2>=0.16`, `shapely>=2.0`, `pgvector>=0.3`, `celery[redis]>=5.4`, `redis>=5.2` (`8.1.0` installed), `pwdlib[argon2]>=0.2.1`, `pyjwt>=2.10`, `slowapi>=0.1.9`, `groq>=1.0` (`1.7.0` installed), `httpx>=0.28` (`0.28.1` installed), `mcp>=2.3`.
  - Dev tools: `pytest>=8.3`, `ruff>=0.8`.
  - `langgraph` is **not installed yet** (subject to PB1 dependency gate). No `torch`, `scikit-learn`, or `pandas` in runtime dependencies.
- **API Prefix & Live OpenAPI Routes (`app/main.py`):**
  - `API_PREFIX = "/api/v1"`.
  - Verified live `/openapi.json` paths:
    - `GET /health`
    - `POST /api/v1/auth/login`, `/refresh`, `/logout`, `/change-password`; `GET /api/v1/auth/me`
    - `GET /api/v1/turbine-classes`, `GET /api/v1/turbine-classes/{class_id}`, `GET /api/v1/turbine-classes/{class_id}/power-curve`
    - `GET, POST /api/v1/sites`, `GET, PATCH, DELETE /api/v1/sites/{site_id}`
    - `GET /api/v1/sites/{site_id}/resource`, `/yield`, `/yield/ml`; `POST /api/v1/sites/{site_id}/what-if`, `/summary`
    - `GET, PUT /api/v1/sites/{site_id}/turbines`, `POST /api/v1/sites/{site_id}/layout/generate`, `PATCH /api/v1/sites/{site_id}/turbines/{label}`
    - `GET /api/v1/reference-sites`, `GET /api/v1/reference-sites/rank`
    - `GET /api/v1/docs/search`
    - `POST /api/v1/chat`, `POST /api/v1/chat/stream`
  - `/mcp` (FastMCP Streamable HTTP) is appended directly to `app.router.routes` outside `/api/v1`.
- **Auth, Rate Limiting, Errors & Structured Logging:**
  - Auth: `CurrentUser` (`app/api/deps.py`) enforces Bearer JWT and raises `UnauthorizedError(..., code="NOT_AUTHENTICATED")` (HTTP `401`) when missing/invalid.
  - Error envelope (`app/core/errors.py`): `{"error": {"code": "...", "message": "...", "details": {...}}}`. Unhandled exceptions log stack traces server-side and return generic `500 INTERNAL_ERROR`.
  - Rate limiter (`app/core/rate_limit.py`): `slowapi.Limiter` with `storage_uri="memory://"`. `@limiter.limit(chat_limit)` reads `Settings.chat_rate_limit` (default `"20/minute"`) and returns `429 RATE_LIMITED` with `Retry-After: 60`.
  - Logging (`app/core/logging.py`): `JsonFormatter` writes single-line JSON logs to `stdout` (`ts`, `level`, `logger`, `msg`, optional `requestId`, plus `extra={...}` fields).
- **JSON Casing Convention:**
  - Auth, sites, and turbine classes use `CamelModel` (`camelCase`).
  - All screening endpoints (P2–P8: `resource`, `yield`, `yield/ml`, `summary`, `reference-sites`, `rank`, `what-if`, `docs/search`, `chat`) use `pydantic.BaseModel` (`snake_case`). New advisor and forecast endpoints follow `snake_case`.
- **Existing Reusable Services (do not duplicate):**
  - `app/services/site_service.py`: `list_sites(db, owner)`, `get_site(db, owner, site_id)` (owner-scoped, raises `404 SITE_NOT_FOUND`), `point_lat_lon(site.center) -> (lat, lon)`, `BD_SITE_NAMES`.
  - `app/services/resource_service.py`: `get_site_resource(db, owner, site_id)` and `get_resource_for_coords(lat, lon, site_id=...)` -> `SiteResourceOut`.
  - `app/services/yield_service.py`: `compute_site_yield(db, site)` and `get_site_yield(db, owner, site_id)` -> `SiteYieldOut` (wraps `app.physics.aep.compute_physics_yield`).
  - `app/services/ml_service.py`: `compute_site_yield_ml(db, site)` and `get_site_yield_ml(db, owner, site_id)` -> `SiteYieldMLOut`; `load_ml_correction()` -> `MLCorrectionArtifact` (`training_ws_min_ms = 4.0616`, `training_ws_max_ms = 7.2996`; among the 10 BD sites, only `sirajganj` at `3.7482 m/s` flags `extrapolating=True`).
  - `app/services/ranking_service.py`: `rank_bangladesh_sites(db, sort_by="physics_cf", turbine_class_id="g36")` -> `BangladeshRankingOut`.
  - `app/services/chat_service.py`: `get_client()`, `get_models()`, `is_retryable_model_error()`, `ChatUnavailableError`, `ALL_MODELS_FAILED_MESSAGE`, `DEFAULT_GROQ_MODELS = ("openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b")`.
  - `app/services/summary_service.py`: `build_summary_warnings(...)`, `_complete_summary(...)`, and `SummaryLanguage = Literal["en", "bn"]` (`app/schemas/summary.py`).
  - `app/services/turbine_service.py` & `app/physics/power.py`: `get_class(db, class_id)` -> `TurbineClass`; `power.power_kw(cls, v)` computes electrical output in kW at hub-height wind speed `v` (m/s).
- **Capacity & Coordinate Verification (for PB2 & PB4):**
  - `Site.center` (`app/models/site.py`) is PostGIS `Geography(geometry_type="POINT", srid=4326)` storing `(lon, lat)` in WGS84 degrees; `site_service.point_lat_lon(site.center)` returns `(lat: float, lon: float)`.
  - Existing yield code (`app/services/yield_service.py`, `app/services/ml_service.py`, `app/physics/aep.py`) determines farm capacity from placed turbines (`n_turbines = len(site.turbines)`) and `cls = turbine_service.get_class(db, site.turbine_class_id)` (`rated_power_kw = float(cls.rated_kw)`):
    `capacity_mw = (n_turbines * rated_power_kw) / 1000.0`.
    Edge case: a site with `0` placed turbines (`len(site.turbines) == 0`) has `capacity_mw = 0.0` and `aep_mwh = 0.0`.
  - Seeded turbine classes (`alembic/versions/20261120_0003_turbine_classes.py`):
    - `g36`: `3600 kW` (`3.6 MW`), `rotor_d_m = 120`, `hub_h_m = 90`, `v_in = 3.0`, `v_rated = 11.5`, `v_out = 25.0`
    - `g45`: `4500 kW` (`4.5 MW`), `rotor_d_m = 145`, `hub_h_m = 105`, `v_in = 3.0`, `v_rated = 11.0`, `v_out = 25.0`
    - `g62`: `6200 kW` (`6.2 MW`), `rotor_d_m = 170`, `hub_h_m = 125`, `v_in = 3.0`, `v_rated = 10.5`, `v_out = 25.0`
- **Redis & Static Data Files:**
  - `redis==8.1.0` is installed and `Settings.redis_url` (default `"redis://localhost:6379/0"`) is wired as shown in `app/services/health_service.py`.
  - Static JSON artifacts live in `app/data/` (`reference_sites.json`, `ml_correction.json`) and are cached in-process with `@lru_cache`.
- **Tests & Postman Guardrails:**
  - `tests/conftest.py` requires `TEST_DATABASE_URL` pointing to a local `*_test` database, clears `GROQ_API_KEY` and `GEMINI_API_KEY`, and resets `limiter` per test.
  - `docs/postman/postman_collection.json` top-level folders in order: `Health`, `Authentication`, `Turbine Classes`, `Sites`, `Chat`, `Pallab - features` (12 requests), `Shadman - tests` (51 requests; `tests/test_postman_s6.py` asserts `"Shadman - tests"` is last).
  - **Guardrail 1 (`tests/test_p9_handoff.py`):** currently asserts exact list equality `[item["name"] for item in items] == EXPECTED_PALLAB_REQUESTS` on `"Pallab - features"`. Per Pallab's approval, in PB1 (the step that first appends requests to `"Pallab - features"`), update line 105 minimally to a prefix assertion (`[item["name"] for item in items[: len(EXPECTED_PALLAB_REQUESTS)]] == EXPECTED_PALLAB_REQUESTS`) so the original 12 requests remain present, unchanged, and in order while allowing appended requests after them. Do not delete or loosen anything else in that test, and report the exact before/after of the assertion in PB1's final message.
  - **Guardrail 2 (`tests/test_postman_s6.py` & other Postman tests):** verified across all `tests/*.py` files that no other test pins the exact `"Pallab - features"` request list or full top-level folder list (`tests/test_postman_s6.py:94` and `tests/test_mcp_site_resource.py:267` only require `"Shadman - tests"` to remain last; `tests/test_postman_s6.py:223` pins the last two keys `["coxBazarSiteId", "sirajganjSiteId"]` of `docs/postman/postman_env.json`, so PB1–PB4 should reuse existing env vars unless coordinated). Both Postman files must keep LF-only line endings ending with `}\n` (`"\r" not in raw`).

---

## Step PB1: LangGraph advisor with the Technical node

- **Goal:** Add one new JWT-protected LangGraph advisor endpoint beside existing chat (`POST /api/v1/chat` and `/chat/stream` remain untouched), running `understand -> technical -> compare -> answer` with at most 2 LLM calls, real service data only, bounded inputs, honest `actions`, and stdlib process memory logging.
- **Branch name:** `feat/advisor-technical`
- **Blueprint reference:** `docs/AEOLUS_BLUEPRINT_V2.md` sections 4.1–4.5.
- **Gates before coding:**
  - **Dependency gate:** Before adding `langgraph` to `pyproject.toml`, inspect via `uv` and report: (a) the exact `langgraph` version (must be a stable release, not a pre-release), (b) Python `3.12` compatibility, and (c) the full list of new packages the `uv.lock` change would add (must not include `torch`, `numpy`, `pandas`, or `scikit-learn`), then wait for Pallab's explicit `"yes"`. Follow the installed version's documentation rather than memory. Use the existing `groq.Groq` client directly inside plain Python graph nodes (no `langchain-groq` wrapper or extra heavy dependencies).
- **Files likely touched:**
  - `pyproject.toml`, `uv.lock` (adding `langgraph` after gate approval)
  - `app/core/memory.py` `(new)` — stdlib-only process memory helper (`resource` / `/proc/self/status` on Linux, safe fallback on Windows)
  - `app/main.py` — register `advisor.router` under `API_PREFIX` and emit startup memory log line in `lifespan`
  - `app/schemas/advisor.py` `(new)` — request/response Pydantic schemas (`snake_case`)
  - `app/services/advisor_service.py` `(new)` — LangGraph state/graph wiring, Groq calls #1 & #2 with `chat_service` model fallback, service orchestration, first-call memory log line
  - `app/api/routers/advisor.py` `(new)` — `POST /api/v1/advisor` route (`CurrentUser`, `@limiter.limit(chat_limit)`)
  - `tests/test_advisor_api.py` `(new)`
  - `tests/test_p9_handoff.py` — minimally update line 105 from exact equality to a prefix check verifying the original 12 requests in `"Pallab - features"` remain unchanged and in order while allowing appended requests after them (report exact before/after in PB1's final message)
  - `docs/postman/postman_collection.json` — append advisor request(s) to `"Pallab - features"` (LF endings)
  - `docs/API_CONTRACT_EXPANSION.md` `(new)` — record verified `/openapi.json` contract for PB1
  - `docs/PROGRESS_EXPANSION_PALLAB.md`
- **API contract (PB1 — CONFIRMED):**
  - Endpoint: `POST /api/v1/advisor` (Bearer JWT via `CurrentUser`; rate-limited via `chat_limit`; follow live `/openapi.json` prefix `/api/v1` and screening `snake_case`).
  - Request (`AdvisorIn`, `BaseModel`, `extra="forbid"`):
    - `question: str` (required, stripped non-empty, `min_length=1`, `max_length=1000`)
    - `site_ids: list[uuid.UUID] | None = None` (optional, bounded `max_length=5`)
    - `language: Literal["en", "bn"] | None = None` (optional)
  - Response (`AdvisorOut`, `BaseModel`, `snake_case`):
    - `answer: str`
    - `language: Literal["en", "bn"]`
    - `sites: list[AdvisorSiteOut]` where each item has `site_id`, `name`, `extrapolating: bool`, and `technical`:
      - `resource`: `{"mean_ws_ms", "weibull_k", "weibull_a"}` (plus matched reference/metadata if needed)
      - `physics`: `{"aep_mwh", "capacity_factor"}`
      - `ml`: `{"aep_mwh", "capacity_factor", "correction_factor"}`
      - **Important:** `financial` does **not** exist on `sites[]` in PB1 (added in PB2).
    - `ranking: list[...]` — one row per evaluated site, ordered descending by `physics_cf` (`ranking_service.DEFAULT_SORT_BY = "physics_cf"`; name this metric explicitly in `docs/API_CONTRACT_EXPANSION.md`). Every row must show both physics and ML values (plus `extrapolating`). With **exactly 1 site**, return that single row (`rank` 1 of 1) built from the already-fetched numbers and marked `"single site, no comparison"` (do **not** call `rank_bangladesh_sites` just to add context).
    - `actions: list[AdvisorActionOut]` (`name`, `kind`, `status` in `completed | failed | skipped`, `summary`, `duration_ms`) — only real calls/steps that happened
    - `sources: list[str]`
    - `disclaimer: str = "demo screening data, not bankable"`
    - **Important:** `report` does **not** exist at the top level in PB1 (added in PB3).
- **Graph & bounds details:**
  - Nodes:
    1. `understand`: LLM call #1 via existing Groq client + fallback (`max_tokens` bounded, single-round JSON extraction) to select up to 5 owned site IDs, language, and intent; **skipped** (action status `"skipped"`) when `site_ids` is explicitly supplied. Only when `site_ids` is omitted and the user asks which sites are best may the flow call `ranking_service.rank_bangladesh_sites` to pick up to 5 sites, and that call must appear in `actions`.
    2. `technical`: plain Python calling `site_service.get_site`, `resource_service.get_resource_for_coords` (or `get_site_resource`), `yield_service.compute_site_yield`, and `ml_service.compute_site_yield_ml`. Per-site failures record a `"failed"` action and partial result rather than crashing with 500 when safe.
    3. `compare`: plain Python ordering the evaluated sites descending by `physics_cf` (showing physics and ML values in every row; for 1 site, returning rank 1 of 1 marked `"single site, no comparison"` without calling `rank_bangladesh_sites`).
    4. `answer`: LLM call #2 via existing Groq client + fallback (`max_tokens` bounded) explaining **only** the fetched structured numbers and caveats (physics conservative vs ML upper-range scenario, `extrapolating` warning, non-bankable disclaimer).
  - Hard cap: **at most 2 LLM calls** per request; 0 tool-calling loops.
  - Memory logs: log process RSS in MB at startup (`lifespan`) and once after the first advisor request completes, using stdlib only (`msg: "process memory"` with `phase="startup"|"first_advisor_call"` and `rss_mb`).
- **Tests & checks required:**
  - Mocked Groq client (`unittest.mock` / `monkeypatch`):
    - Proves at most 2 LLM calls when `site_ids` is omitted, and at most 1 LLM call when `site_ids` is provided (`understand` marked `"skipped"`).
    - Proves `actions` match actual executed steps (`completed`, `skipped`, `failed`).
    - Proves 1-site ranking returns 1 row (`rank 1 of 1`, marked `"single site, no comparison"`) without calling `rank_bangladesh_sites`; multi-site ranking orders by `physics_cf` descending with physics and ML values in every row; "best sites" without `site_ids` records `rank_bangladesh_sites` in `actions`.
    - Proves `401 NOT_AUTHENTICATED` without Bearer token; `422 VALIDATION_ERROR` on empty/oversized `question` or `> 5` `site_ids`.
    - Proves partial failure (e.g., unknown/other-user `site_id` or service failure on one site) returns a `"failed"` action instead of crashing when other data succeeds, and `503 CHAT_UNAVAILABLE` if Groq fails/unconfigured.
    - Proves physics and ML values appear together, `extrapolating` flag is present, `disclaimer` is present, and keys `financial` / `report` are absent in PB1.
    - Proves memory logger emits startup and first-advisor-call log lines.
  - Run `uv run ruff check app tests scripts` and `uv run pytest` (or `docker compose run --rm api ...`).
- **Acceptance checks:**
  - `POST /api/v1/chat` and `POST /api/v1/chat/stream` unchanged and tests still pass.
  - Postman `"Pallab - features"` updated (append-only) with valid request body and test script.
  - `docs/API_CONTRACT_EXPANSION.md` created from live `/openapi.json`.
  - Render log instructions provided for reading the memory log line.
- **Risks & dependencies:**
  - `langgraph` transitive dependencies pushing Render memory above +80 MB / 512 MB total (mitigated by dependency gate + startup/first-call RSS logging).
  - `tests/test_p9_handoff.py` list check failing unless updated alongside Postman additions.
  - Depends on existing `chat_service`, `site_service`, `resource_service`, `yield_service`, `ml_service`, `ranking_service`.

---

## Step PB2: Financial node

- **Goal:** Add a pure-Python Financial node to the advisor graph calculating LCOE and NPV in BDT side by side for both physics AEP and ML AEP, plus editable/validated assumptions echoed in every response.
- **Branch name:** `feat/advisor-financial`
- **Blueprint reference:** `docs/AEOLUS_BLUEPRINT_V2.md` section 4.6.
- **Gates before coding:**
  - **Approval gate:** No real Bangladesh cost/tariff data exists in the repo. Before writing code or defaults, propose placeholder defaults for every editable input, label each `"illustrative assumption, not Bangladesh market data"`, list them for Pallab, and wait for explicit approval. Record the approved values in `docs/FINANCIAL_ASSUMPTIONS.md`.
- **Files likely touched:**
  - `app/data/financial_assumptions.json` `(new, unverified path)` — approved placeholder assumptions loaded via `@lru_cache`
  - `docs/FINANCIAL_ASSUMPTIONS.md` `(new)` — approved placeholder assumptions & caveats
  - `app/services/financial_service.py` `(new)` — pure-Python LCOE & NPV calculations (no new dependencies)
  - `app/schemas/advisor.py` — add validated `assumptions` overrides on `AdvisorIn` and `financial` block on `AdvisorSiteOut`
  - `app/services/advisor_service.py` — insert `financial` node between `technical` and `compare`, record real `financial.*` actions
  - `tests/test_financial_service.py` `(new)`
  - `tests/test_advisor_api.py`
  - `docs/postman/postman_collection.json` — update/append `"Pallab - features"` example/checks if needed (append-only rule: add a PB2 financial test request rather than modifying existing PB1 request if preserving strict append-only)
  - `docs/API_CONTRACT_EXPANSION.md`
  - `docs/PROGRESS_EXPANSION_PALLAB.md`
- **Inputs & capacity derivation:**
  - Editable inputs (loaded from JSON defaults, overridable per request within validated bounds):
    - `capex_bdt_per_mw` (BDT per MW installed, `> 0`)
    - `fixed_opex_bdt_per_mw_year` (BDT per MW per year, `>= 0`)
    - `variable_opex_bdt_per_mwh` (BDT per MWh, `>= 0`)
    - `tariff_bdt_per_mwh` (BDT per MWh sold, `>= 0`)
    - `discount_rate` (fraction per year, `0.0 <= r <= 1.0`)
    - `project_life_years` (integer, `1 <= N <= 40`)
    - `degradation_per_year` (fraction per year, `0.0 <= d <= 0.05`)
  - Derived capacity (verified against `yield_service.py` & `ml_service.py`):
    - `capacity_mw = (n_turbines * rated_power_kw) / 1000.0`
- **Formulas (to be included in code comments):**
  ```
  E_t       = AEP_mwh * (1 - degradation)^(t - 1)                    for t = 1..N
  Capex     = capex_bdt_per_mw * capacity_mw                         at t = 0
  Opex_t    = fixed_opex_bdt_per_mw_year * capacity_mw + variable_opex_bdt_per_mwh * E_t
  Revenue_t = tariff_bdt_per_mwh * E_t

  NPV  = - Capex + sum_{t=1..N} (Revenue_t - Opex_t) / (1 + r)^t
  LCOE = ( Capex + sum_{t=1..N} Opex_t / (1 + r)^t ) / ( sum_{t=1..N} E_t / (1 + r)^t )
  ```
  - **Explicitly excluded:** No IRR (optional OPT2). No DSCR.
  - **Edge cases & labelling:**
    - If `AEP_mwh <= 0` (e.g., `n_turbines == 0`), `lcoe_bdt_per_mwh = None` with a stated reason string (never divide by zero).
    - `discount_rate == 0.0` handled cleanly (`(1 + 0)^t = 1.0`, undiscounted sum).
    - Both `physics` (`lcoe_bdt_per_mwh`, `npv_bdt`, optional `lcoe_note`) and `ml` (`lcoe_bdt_per_mwh`, `npv_bdt`, optional `lcoe_note`) always calculated and returned side by side, with ML figures explicitly labelled an upper-range scenario and assumptions labelled `"illustrative assumption, not Bangladesh market data"`.
- **API contract additions (PB2):**
  - `AdvisorIn`: optional `assumptions` override object (all 7 editable keys optional, `extra="forbid"`, bounded).
  - `AdvisorSiteOut`: adds `"financial": {"physics": {...}, "ml": {...}, "assumptions": {...}, "assumption_label": "illustrative assumption, not Bangladesh market data"}`.
- **Tests & checks required:**
  - Exact hand-calculated arithmetic test (explicitly showing step-by-step expected `E_t`, `Capex`, `Opex_t`, `Revenue_t`, `NPV`, and `LCOE`).
  - `AEP_mwh = 0` -> `lcoe_bdt_per_mwh is None` with reason.
  - `discount_rate = 0` test.
  - Invalid/out-of-bounds overrides rejected with `422 VALIDATION_ERROR`.
  - Both physics and ML financial results present in advisor response; `ruff` and `pytest` pass.
- **Acceptance checks:**
  - `docs/FINANCIAL_ASSUMPTIONS.md` matches approved defaults and `app/data/financial_assumptions.json`.
  - Postman `"Pallab - features"` and `docs/API_CONTRACT_EXPANSION.md` updated.
- **Risks & dependencies:**
  - Blocked on Pallab's approval of placeholder financial defaults at the start of PB2.
  - Depends on PB1 (`advisor_service.py`, `advisor.py`).

---

## Step PB3: Reporting node

- **Goal:** Add a Reporting node to the advisor graph that builds deterministic structured `report.sections` from real numbers and uses LLM call #2 to write a grounded English or Bangla narrative, without altering `POST /api/v1/sites/{site_id}/summary`.
- **Branch name:** `feat/advisor-reporting`
- **Blueprint reference:** `docs/AEOLUS_BLUEPRINT_V2.md` section 4.7.
- **Files likely touched:**
  - `app/reports/advisor_report.py` or `app/services/reporting_service.py` `(new)` — deterministic `report.sections` builder (note `app/reports/__init__.py` already exists)
  - `app/schemas/advisor.py` — add `report` (`{"sections": [...]}`) to `AdvisorOut`
  - `app/services/advisor_service.py` — wire deterministic section builder + bilingual (`en`/`bn`) LLM call #2 using `SummaryLanguage` and language instruction patterns from `app/services/summary_service.py`
  - `tests/test_advisor_reporting.py` `(new)`
  - `tests/test_advisor_api.py`
  - `docs/postman/postman_collection.json` — append Bangla/report verification request in `"Pallab - features"`
  - `docs/API_CONTRACT_EXPANSION.md`
  - `docs/PROGRESS_EXPANSION_PALLAB.md`
- **Contract & behavior details:**
  - Structured `report.sections` built deterministically by code from real fetched/calculated data:
    - Site overview
    - Wind resource
    - Physics vs ML yield (including `extrapolating` flag)
    - Financial results with assumptions (from PB2)
    - Forecast (only if PB4 data was fetched in the same request — omitted otherwise, and omitted in v1 since PB4 is independent)
    - Data sources
    - Limitations
    - Disclaimer (`"demo screening data, not bankable"`)
  - Sections appear **only** when their underlying data exists. No empty or fabricated `P50`/`P75`/`P90` entries.
  - LLM call #2 writes `answer` (narrative) strictly from `report.sections` in `"en"` or `"bn"`. Total LLM calls remain **at most 2** per request.
  - Existing `POST /api/v1/sites/{site_id}/summary` and `summary_service.py` behavior remain completely unchanged.
- **Tests & checks required:**
  - Structured `report.sections` match underlying technical and financial numbers exactly.
  - Missing/failed sub-results omit the corresponding sections rather than emitting placeholders or P50/P75/P90.
  - Bilingual (`"en"` and `"bn"`) narrative path tested with mocked Groq.
  - Still at most 2 LLM calls per request; existing `tests/test_site_summary_api.py` still passes untouched.
  - `ruff` and `pytest` pass.
- **Acceptance checks:**
  - Postman `"Pallab - features"` and `docs/API_CONTRACT_EXPANSION.md` updated.
- **Risks & dependencies:**
  - Keeping bilingual narrative prompts tightly constrained so Groq neither hallucinates numbers nor drops required caveats.
  - Depends on PB1 and PB2.

---

## Step PB4: Wind forecast

- **Goal:** Add an independent site-level Open-Meteo hourly wind forecast endpoint converted to expected turbine power/energy using the site's existing turbine class power curve, with Redis caching and stale-cache fallback.
- **Branch name:** `feat/wind-forecast`
- **Blueprint reference:** `docs/AEOLUS_BLUEPRINT_V2.md` section 5.
- **Pre-coding verification gate:**
  - Check Open-Meteo's current official documentation (`https://open-meteo.com/en/docs`) before writing code to confirm exact endpoint URL, hourly wind speed/direction variable names, wind-speed height(s) (e.g., `10m`, `80m`, `100m`, `120m` — `unverified` until PB4 inspection), units, and free-tier non-commercial terms.
- **Files likely touched:**
  - `app/schemas/forecast.py` `(new)`
  - `app/services/forecast_service.py` `(new)` — Open-Meteo `httpx` client (short timeout), Redis fresh + stale cache, power-curve conversion via `app.physics.power.power_kw`
  - `app/api/routers/sites.py` — add `GET /{site_id}/forecast`
  - `app/core/config.py` — optional Open-Meteo URL / timeout / cache TTL settings with safe defaults (if needed)
  - `tests/test_forecast_api.py` `(new)`
  - `docs/postman/postman_collection.json` — append forecast request(s) in `"Pallab - features"`
  - `docs/API_CONTRACT_EXPANSION.md`
  - `docs/PROGRESS_EXPANSION_PALLAB.md`
- **API contract (PB4 — CONFIRMED; verify Open-Meteo heights/variables in PB4 docs):**
  - Endpoint: `GET /api/v1/sites/{site_id}/forecast?hours=24|48|72` (default `24`; Bearer JWT `CurrentUser`; owner-scoped `404 SITE_NOT_FOUND`).
  - Inputs from site & turbine class:
    - Coordinates: `site_service.point_lat_lon(site.center)` -> `(lat, lon)` WGS84 degrees.
    - Turbine class & curve: `turbine_service.get_class(db, site.turbine_class_id)` (`hub_h_m`, `rated_kw`, `v_in`, `v_rated`, `v_out`) and `n_turbines = len(site.turbines)`, evaluated with `app.physics.power.power_kw(cls, v)`.
    - Missing coordinates or missing/invalid turbine class/power curve returns an actionable `AppError` (never fabricated values).
  - Height rule (CONFIRMED): first verify in Open-Meteo's own current documentation which wind-speed heights it offers; use the **nearest documented height** with **NO silent shear scaling**. Return `wind_height_m` (the height actually used from Open-Meteo), `hub_height_m` (the turbine class's `hub_h_m`), and `height_difference_m`, and write the mismatch in `assumptions` in plain words (e.g., that the forecast wind speed is at `X m` while the hub is at `Y m`, with no vertical shear scaling applied).
  - Response fields (`SiteForecastOut`, `snake_case`):
    - `site_id`, `forecast_source`, `generated_at`, `forecast_hours`, `wind_height_m`, `hub_height_m`, `height_difference_m`, `assumptions`, `series[]` (`timestamp`, `wind_speed_ms`, `wind_direction_deg`, `estimated_power_kw`, `interval_energy_kwh`), `total_estimated_energy_kwh`, `estimated_capacity_factor` (present only when rated capacity `> 0`, otherwise `None`), `stale: bool`, `disclaimer: "demo screening data, not bankable"`.
  - Caching & resilience:
    - Short external `httpx` timeout (e.g., `5.0` s).
    - Redis cache keyed by rounded coordinates, variables, and `hours` window, retaining a stale fallback copy with `generated_at`.
    - If Open-Meteo fails and stale cache exists, serve stale cache with `stale: true` and its original `generated_at`. If Redis itself is down, continue without crashing.
  - **Isolation:** Not wired into the advisor in v1.
- **Tests & checks required:**
  - Mocked `httpx` Open-Meteo provider and mocked/isolated Redis cache:
    - Valid `24` / `48` / `72` forecast conversion matching `app.physics.power.power_kw` arithmetic.
    - Verifies `wind_height_m`, `hub_height_m`, `height_difference_m`, and plain-language height-mismatch note in `assumptions` with no silent shear scaling.
    - Invalid `hours` rejected (`422 VALIDATION_ERROR`).
    - `401 NOT_AUTHENTICATED` without token; `404 SITE_NOT_FOUND` for unknown/other-user site.
    - Missing coordinates or missing power curve returns actionable error, never fabricated numbers.
    - Fresh cache hit (`stale=false`) and provider-failure stale fallback (`stale=true` + original `generated_at`).
    - Provider failure with no cache returns clean error (`502`/`503`).
    - `n_turbines == 0` yields `estimated_capacity_factor = None` (or `0` energy without division by zero).
  - `ruff` and `pytest` pass.
- **Acceptance checks & post-PB4 handoff:**
  - Postman `"Pallab - features"` and `docs/API_CONTRACT_EXPANSION.md` updated.
  - Remind Pallab after PB4: copy `docs/API_CONTRACT_EXPANSION.md` into `windai-frontend` at `docs/backend/`, deploy, read the memory log line in Render logs, and run live smoke checks.
- **Risks & dependencies:**
  - Open-Meteo variable availability at specific hub heights (e.g., 90 m / 105 m / 125 m vs 80 m / 100 m / 120 m) must be checked in Open-Meteo's live docs before coding.
  - Independent of PB1–PB3 at runtime (can be verified standalone).
