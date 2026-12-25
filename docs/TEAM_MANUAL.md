# Aeolus AI — Team Manual & Backend Runbook

> **Scope & Disclaimer:** AEOLUS provides **screening-level wind resource and energy assessment** for Bangladesh. All reference, physics yield, ML-corrected yield, summary, ranking, and what-if responses carry `"disclaimer": "demo screening data, not bankable"` and are **never bankable**.

---

## 1. Overview & Team Split

- **Stack:** FastAPI · Python 3.12 · SQLAlchemy 2 · Alembic · PostgreSQL 16 + PostGIS + `pgvector` · Redis 7 · Celery · `uv` · Docker Compose.
- **Deployment Target:** Render (free plan, ~512 MB RAM, Singapore) + Neon Postgres (direct URL, pooling off). The frontend is the `frontend/` folder of this repository, hosted on Vercel (`https://aeolusai.vercel.app`).
- **Team Ownership:**
  - **Pallab (Backend):** FastAPI API, PostGIS/pgvector migrations, physics & pure-Python ML services, site-aware Groq chat + tool calling, bilingual AI summary, RAG ingestion/search, BD ranking, non-mutating what-if simulation, and `"Pallab - features"` in the shared Postman collection (`docs/archive/PLAN_PALLAB.md`, `docs/archive/PROGRESS_PALLAB.md`).
  - **Shadman (MCP Server & Postman Tests):** MCP server consuming reusable backend services under `app/services/`, plus `"Shadman - tests"` in the shared Postman collection (`docs/archive/PLAN_SHADMAN.md` — never edited by backend steps).

---

## 2. Local Setup, Migrations & Seeding Runbook

### 2.1 Environment file (`.env`)

1. Copy `.env.example` to `.env` (`.env` is git-ignored — **never read, print, edit in commits, or commit `.env` or `data/raw/`**):
   ```powershell
   Copy-Item .env.example .env
   ```
2. Generate `JWT_SECRET` (minimum 32 characters):
   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
3. Set `POSTGRES_PASSWORD` (for local Docker `db`) and optionally `GROQ_API_KEY` (chat/summary) and `GEMINI_API_KEY` (RAG ingestion/search).

### 2.2 Start the Docker Compose Stack

Build and start `db` (`Dockerfile.db`, `postgis/postgis:16-3.5` + `postgresql-16-pgvector`), `redis` (`redis:7-alpine`), `api`, and `worker`:

```powershell
docker compose up --build
```

- Host ports: API `8000` (`http://localhost:8000`, Swagger at `/docs`), Postgres `5433` (mapped to container `5432` to avoid local Postgres clashes), Redis `6379`.
- `api` automatically runs `alembic upgrade head` before starting `uvicorn app.main:app` with `--reload`.
- Leaving `DATABASE_URL` empty in `.env` uses the local `db` container. Setting `DATABASE_URL` points both `api`/`worker` and CLI commands (`alembic`, `app.cli`) to that hosted Postgres (e.g., Neon).

### 2.3 Offline Data Preparation (`scripts/prepare_data.py`)

`data/raw/training_table.csv` (40 rows × 26 columns) and `data/raw/training_table_log.json` are git-ignored and **never** required at API runtime. To regenerate the checked-in JSON artifacts (`app/data/reference_sites.json` and `app/data/ml_correction.json`) offline using `uv` (keeping `pandas` and `scikit-learn` out of the server runtime):

```powershell
uv run --with pandas --with scikit-learn python scripts/prepare_data.py
```

### 2.4 Database Migrations (Alembic)

```powershell
docker compose run --rm api alembic upgrade head
docker compose run --rm api alembic current
```

Applied migrations (`alembic/versions/`):
1. `0001` (`20261119_0001_enable_postgis.py`): Enables PostGIS extension.
2. `0002` (`20261119_0002_auth_users_and_refresh_tokens.py`): Creates `users` and `refresh_tokens`.
3. `0003` (`20261120_0003_turbine_classes.py`): Creates and seeds `turbine_classes` (`g36`, `g45`, `g62`).
4. `0004` (`20261121_0004_sites_and_turbines.py`): Creates `sites` and `turbines` with PostGIS `geography(Point, 4326)` columns and GIST indexes.
5. `0005` (`20261210_0005_pgvector_doc_chunks.py`): Runs `CREATE EXTENSION IF NOT EXISTS vector` and creates `doc_chunks` with `Vector(768)` embeddings.
6. `0006`: Adds where a site came from (by hand, or by which agent).
7. `0007`: Creates the tables of the `/docs` page: settings, versions, photos, views.

### 2.5 Operator CLI (`python -m app.cli`)

Run inside the running `api` container (or via `docker compose run --rm api ...`):

```powershell
# 1. Create the single admin user interactively (never pass passwords as CLI flags)
docker compose exec api python -m app.cli create-admin
# Optional flags: --email <email> | --reset-password

# 2. Seed all 10 Bangladesh screening sites for the admin (idempotent)
docker compose exec api python -m app.cli seed-sites

# 3. Embed rag_docs/*.md into PostgreSQL pgvector (`doc_chunks`, requires GEMINI_API_KEY)
docker compose exec api python -m app.cli ingest-docs
```

- `seed-sites` creates all 10 BD sites from `app/data/reference_sites.json` (`bob_north`, `chittagong_coast`, `cox_bazar`, `feni_coastal`, `hatiya_island`, `kutubdia_island`, `sandwip_offshore`, `sirajganj`, `st_martins`, `teknaf`) using `model="g36"`, `radius=3000` m, `count=n_turbines`, `layout_dir=round(dominant_dir_deg) % 360`. Note: `Sirajganj` (`24.45°N`) triggers `OUTSIDE_STUDY_REGION` (`89–93°E, 15.5–23°N`) as expected.
- `ingest-docs` chunks all 10 files in `rag_docs/*.md`, embeds them via Gemini `gemini-embedding-001` (`768` dimensions, L2-normalized), and replaces `doc_chunks` idempotently.

---

## 3. Environment Variables Reference

Defined in `app/core/config.py` (`Settings`) and `.env.example`:

| Variable | Required? | Default / Example | Behavior & Notes |
|---|---|---|---|
| `ENVIRONMENT` | No | `development` | Use `production` on Render. |
| `LOG_LEVEL` | No | `INFO` | Structured JSON logging level. |
| `DATABASE_URL` | Yes in prod | Local compose `db` | Direct Postgres URL (`postgresql://...` auto-switches to `postgresql+psycopg://`). For Neon, disable pooling. |
| `REDIS_URL` | Yes | `redis://localhost:6379/0` | Used by `/health` and Celery worker (`redis://redis:6379/0` in compose). |
| `JWT_SECRET` | **Yes** | (≥ 32 chars) | App fails fast at startup if missing or < 32 chars. |
| `ACCESS_TOKEN_MINUTES` | No | `30` | `1..1440` minutes. |
| `REFRESH_TOKEN_DAYS` | No | `7` | `1..90` days (sliding rotation with reuse detection). |
| `LOGIN_RATE_LIMIT` | No | `5/minute` | Per client IP on `/auth/login` and `/auth/change-password`. |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | No | empty | Optional first-start admin bootstrap when `users` is empty; prefer `create-admin` CLI and remove password after. |
| `GROQ_API_KEY` | Optional | empty | Missing -> API starts; `POST /chat`, `POST /chat/stream`, and `POST /sites/{id}/summary` return `503 CHAT_UNAVAILABLE`. |
| `GROQ_MODELS` | No | `openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b` | Comma-separated Groq fallback model IDs; retired/404/busy/timeout models are skipped cleanly. Empty logs a startup warning and returns `503`. |
| `CHAT_RATE_LIMIT` | No | `20/minute` | Per client IP on `/chat`, `/chat/stream`, and `/sites/{id}/summary`. |
| `GEMINI_API_KEY` | Optional | empty | Missing -> API starts; `GET /docs/search` returns `503 RAG_UNAVAILABLE`; chat degrades gracefully by skipping RAG context. |
| `CORS_ORIGINS` | Yes for browser | `http://localhost:5500,http://127.0.0.1:5500` | Comma-separated explicit origins (`*` is rejected). Set to `https://aeolusai.vercel.app` in prod. |
| `PORT` | On Render | `8000` | Must match `Dockerfile` `EXPOSE 8000` on Render. |

---

## 4. Complete API Reference (`/health` & `/api/v1`)

### 4.1 Error Format & JSON Casing Convention

- **Unified Error Shape:** `{"error": {"code": "<CODE>", "message": "<text>", "details": {...}}}` (registered in `app/core/errors.py`). Common codes: `NOT_AUTHENTICATED` / `INVALID_TOKEN` / `TOKEN_EXPIRED` (`401`), `SITE_NOT_FOUND` / `TURBINE_NOT_FOUND` / `TURBINE_CLASS_NOT_FOUND` (`404`), `VALIDATION_ERROR` (`422` with `details.fields`), `RATE_LIMITED` (`429`), `CHAT_UNAVAILABLE` / `RAG_UNAVAILABLE` (`502`/`503`).
- **JSON Casing:**
  - **Health, Auth, Turbine Classes, Sites CRUD & Turbines:** `camelCase` (`CamelModel`) matching the existing frontend store (`accessToken`, `layoutDir`, `layoutInfo`, `rotorDM` aliases `D`/`H`/`rated`/`vin`/`vr`/`vout`).
  - **P2–P8 Screening, Yield, ML, Summary, Docs, Ranking, What-If, and `ChatIn.site_id`:** `snake_case` (`pydantic.BaseModel`), matching `docs/archive/PLAN_PALLAB.md` and `app/data/reference_sites.json`.

### 4.2 Endpoints Table

| Domain | Method & Path | Auth & Rate Limit | Summary & Key Response Fields |
|---|---|---|---|
| **Health** | `GET /health` | None | `{status, db, redis, version}` (`200` if `db=="ok"` and `redis=="ok"`, else `503`). |
| **Auth** | `POST /api/v1/auth/login` | None · `login_limit` | `{email, password}` -> `{accessToken, refreshToken, tokenType, expiresIn}`. |
| **Auth** | `POST /api/v1/auth/refresh` | None | `{refreshToken}` -> rotated `{accessToken, refreshToken, ...}`; replay revokes token family. |
| **Auth** | `POST /api/v1/auth/logout` | Bearer | `{refreshToken}` -> `204` (revokes refresh token). |
| **Auth** | `GET /api/v1/auth/me` | Bearer | `{id, email, createdAt, lastLoginAt}`. |
| **Auth** | `POST /api/v1/auth/change-password` | Bearer · `login_limit` | `{currentPassword, newPassword}` -> `204` (revokes all refresh tokens). |
| **Turbines** | `GET /api/v1/turbine-classes` | Bearer | List `g36`, `g45`, `g62` (`id, name, D, H, rated, vin, vr, vout, rpmMin, rpmMax`). |
| **Turbines** | `GET /api/v1/turbine-classes/{class_id}` | Bearer | Single turbine class (`404 TURBINE_CLASS_NOT_FOUND`). |
| **Turbines** | `GET /api/v1/turbine-classes/{class_id}/power-curve?step=0.5` | Bearer | `[{speed, powerKw, ct}]` for `0..30 m/s` (`step` `0.1..5.0`). |
| **Sites** | `GET /api/v1/sites` | Bearer (owner) | List user's sites with `turbines`, `layoutInfo`, `warnings`. |
| **Sites** | `POST /api/v1/sites` | Bearer (owner) | Create site (`201`) and generate JS-parity layout. |
| **Sites** | `GET /api/v1/sites/{site_id}` | Bearer (owner) | Fetch owned site (`404 SITE_NOT_FOUND` if missing or owned by another user). |
| **Sites** | `PATCH /api/v1/sites/{site_id}` | Bearer (owner) | Partial update; regenerates layout only when geometry/model/dir actually change. |
| **Sites** | `DELETE /api/v1/sites/{site_id}` | Bearer (owner) | Delete site and turbines (`204`). |
| **Sites** | `GET /api/v1/sites/{site_id}/turbines` | Bearer (owner) | List site's turbines (`T01` first). |
| **Sites** | `PUT /api/v1/sites/{site_id}/turbines` | Bearer (owner) | Replace turbine list (`0..80` items, `T01..T99`), recomputes `outside`. |
| **Sites** | `POST /api/v1/sites/{site_id}/layout/generate` | Bearer (owner) | `{keepManual}` -> regenerate layout (`keepManual=false` drops dragged turbines). |
| **Sites** | `PATCH /api/v1/sites/{site_id}/turbines/{label}` | Bearer (owner) | `{lat, lon}` -> move turbine, sets `manual=true`, recomputes `outside`. |
| **Resource** | `GET /api/v1/reference-sites` | Bearer | Optional `?state=BD` filter. Returns `count`, `sites[]`, `disclaimer`. |
| **Resource** | `GET /api/v1/sites/{site_id}/resource` | Bearer (owner) | Nearest reference via haversine: `matched_reference{code,name,state,distance_m}`, `weibull_a`, `weibull_k`, `mean_ws_ms`, `dominant_dir_deg`, `quarterly_mean_ws{q1..q4}`, `monthly_std_ms`, `air_density`, `disclaimer`. |
| **Yield** | `GET /api/v1/sites/{site_id}/yield` | Bearer (owner) | Physics AEP via `app/physics/aep.py`: `site_id`, `matched_reference`, `turbine_class_id`, `n_turbines`, `rated_power_kw`, `physics_aep_mwh`, `physics_cf`, `disclaimer`. |
| **ML Yield** | `GET /api/v1/sites/{site_id}/yield/ml` | Bearer (owner) | Physics + ML upper-range scenario: `physics_aep_mwh`, `physics_cf`, `factor`, `corrected_aep_mwh`, `corrected_cf`, `range_cf{low,high}`, `extrapolating`, `model{trained_on,loo_mae_cf,physics_mae_cf}`, `caveat`, `disclaimer`. |
| **Ranking** | `GET /api/v1/reference-sites/rank` | Bearer | Ranks all 10 BD sites. Query: `sort_by` (`physics_cf` \| `corrected_cf` \| `mean_ws_ms` \| `physics_aep_mwh` \| `corrected_aep_mwh`), `turbine_class_id` (default `g36`). Includes `extrapolating` and `disclaimer`. |
| **What-If** | `POST /api/v1/sites/{site_id}/what-if` | Bearer (owner) | Body: `{count: 1..80, turbine_class_id?: str}`. Non-mutating comparison: `baseline`, `scenario`, `delta` (`*_pct_change` is `null` if baseline has 0 turbines), `extrapolating`, `caveat`, `disclaimer`. |
| **Summary** | `POST /api/v1/sites/{site_id}/summary` | Bearer (owner) · `chat_limit` | Body: `{language: "en" \| "bn"}` (default `"en"`). Uses only supplied site metrics via Groq fallback; returns `summary`, `model_used`, `warnings`, `resource`, `physics_yield`, `ml_yield`, `disclaimer`. |
| **RAG Search** | `GET /api/v1/docs/search?q=...&limit=4` | Bearer | Semantic cosine search over `doc_chunks` (`limit` `1..20`) using Gemini 768-d query embedding: `query`, `count`, `results[{source,content,score}]`. |
| **Chat** | `POST /api/v1/chat` | Bearer · `chat_limit` | Body: `{messages: [{role, content}], site_id?: uuid}`. Plain-text stream (`text/plain; charset=utf-8`), up to 4 Groq tool-call rounds + top-4 RAG context injection. |
| **Chat SSE** | `POST /api/v1/chat/stream` | Bearer · `chat_limit` | Same body as `/chat`. SSE stream (`text/event-stream`) emitting `thinking`, `token`, `error`, and `data: [DONE]`. |

### 4.3 Chat Tools, Model Fallback & Reusable Services (for MCP)

- **Groq Fallback Order (`app/services/chat_service.py` & `GROQ_MODELS`):** Defaults to `openai/gpt-oss-120b` → `qwen/qwen3.8-27b` → `openai/gpt-oss-20b` (overridable via comma-separated `GROQ_MODELS`), skipping to the next unfailed model on HTTP `404` (`model_not_found`), `400` (`model_decommissioned` / `model_not_found`), `429`, `498`, `500`, `502`, `503`, timeouts, and `APIConnectionError` without retrying a failed model twice in one request; reasoning params are only sent to `REASONING_MODELS` (`openai/gpt-oss-120b`). Thinking-only stream failures before answer text fall back transparently; mid-stream failures after answer text emit an interruption notice instead of mixing answers.
- **Chat Tool Loop (`MAX_TOOL_ROUNDS = 4`):** Owner-scoped tools. The first seven are listed here; site design, money, forecast, dashboard and planner tools came later, see `api/site-design.md` and `api/demand.md` (`list_sites`, `get_resource`, `get_yield`, `get_yield_ml`, `list_turbine_classes`, `rank_bd_sites`, `simulate_what_if`), each executing inside a short-lived DB session (`execute_tool_in_new_session`) so request sessions are not held open across Groq streams. Top-4 RAG chunks from `rag_service.retrieve_chat_context` are injected with `Source: <filename>` into the system prompt (silently skipped if `GEMINI_API_KEY` is unset or `doc_chunks` is empty).
- **Reusable Service Layer (`app/services/`):** Shadman's MCP server can call `site_service`, `turbine_service`, `resource_service`, `yield_service`, `ml_service`, `summary_service`, `rag_service`, `ranking_service`, and `what_if_service` directly without HTTP overhead.

---

## 5. Render & Neon Deployment Notes (~512 MB RAM Budget)

1. **Memory Budget (~512 MB RAM on Render Free Plan):**
   - `pyproject.toml` excludes heavy ML/data libraries (`scikit-learn`, `pandas`, `torch`).
   - Physics AEP (`app/physics/aep.py`) integrates numerically over `0..35 m/s` (`step=0.1`) in pure Python.
   - ML correction (`app/services/ml_service.py`) loads `app/data/ml_correction.json` once at startup via FastAPI `lifespan` (`@lru_cache`) and evaluates `exp(intercept + coefficient * mean_ws_ms)` in pure Python.
   - Gemini embeddings (`app/services/rag_service.py`) call the REST API directly via `httpx` instead of bundling heavy Google AI SDKs.
2. **Neon Postgres Setup:**
   - Use Neon's **direct** connection string (pooling off, `?sslmode=require`) in `DATABASE_URL`.
   - `app/core/config.py` rewrites `postgresql://` -> `postgresql+psycopg://` automatically.
   - Migrations `0001` and `0005` run `CREATE EXTENSION IF NOT EXISTS postgis` and `CREATE EXTENSION IF NOT EXISTS vector`; Neon supports both extensions natively.
   - `app/db/session.py` registers `pgvector.psycopg.register_vector` on engine connect (guarding gracefully if migration `0005` has not run yet).
3. **Render Service Checklist:**
   - Web Service (`aeolus-api`, Docker, free plan, Singapore, `PORT=8000`, health check path `/health` or empty).
   - Key Value (`aeolus-redis`) -> `REDIS_URL`.
   - Set env vars: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `ENVIRONMENT=production`, `CORS_ORIGINS=https://aeolusai.vercel.app`, `PORT=8000`.
   - One-time post-deploy setup against Neon (from local container with Neon `DATABASE_URL` in `.env`, or Render shell):
     ```powershell
     docker compose run --rm api alembic upgrade head
     docker compose run --rm api python -m app.cli create-admin
     docker compose run --rm api python -m app.cli seed-sites
     docker compose run --rm api python -m app.cli ingest-docs
     ```
   - Free-tier behavior: Render sleeps after 15 minutes of inactivity (~30–60 s cold start). Rate limiting (`slowapi`) uses in-memory storage (`memory://`), which assumes a single API worker process.

---

## 6. Screening Data Caveats, Traps & Disclaimers

All data details are also documented in `rag_docs/05_data_notes_and_caveats.md` and `app/data/ml_correction.json`:

1. **Dataset Scope:** `app/data/reference_sites.json` contains **40 reference rows**: **30 labelled US wind farms** (`is_labelled: true`) and **10 unlabelled Bangladesh screening sites** (`state == "BD"`, `is_labelled: false`).
2. **Data Trap 1 (Unlabelled BD Rows):** In `data/raw/training_table.csv`, the 10 BD rows had `actual_aep_mwh == physics_aep_mwh` and `correction_factor == 1.0`. Those are **not** measured generation labels — `scripts/prepare_data.py` nulls `actual_aep_mwh`, `actual_cf`, and `correction_factor` for all BD rows and trains only on the 30 US rows.
3. **Data Trap 2 (Corrupted `region` Column):** `region` in the raw CSV falsely labelled US plants as `bangladesh`; it is ignored in favor of `state`.
4. **Data Trap 3 (Physics Underestimation & Wind-Speed Correlation):** ERA5 physics underestimates many US wind farms, with `log(correction_factor)` strongly inversely correlated with `era5_mean_ws_ms` (`intercept=2.781373`, `coefficient=-0.393236`). Leave-one-out on the 30 US farms improves capacity-factor MAE from `0.102236` (physics only) to `0.061915` (ML-corrected).
5. **6 Skipped US Plants in Upstream Log (`training_table_log.json`):** Excluded before modeling due to out-of-range capacity factors: `alta_wind_energy_57294` (`cf=28.985`), `manzana_wind_57484` (`cf=54.625`), `ocotillo_express_57514` (`cf=4.579`), `pryor_mountain_wind_59757` (`cf=6.447`), `solano_wind_7526` (`cf=6.187`), and `windy_flats_wind_57159` (`cf=6.762`).
6. **US-to-Bangladesh Upper-Range Caveat:** Applying the US-trained factor to Bangladesh scales physics output by ~`2.19x` to `3.70x`. **Always present physics yield as the conservative lower screening baseline and ML-corrected yield as an upper-range scenario** — never as a prediction or bankable P50/P90 study.
7. **Extrapolation Flag (`extrapolating`):** Training wind speeds span `4.0616..7.2996 m/s`. **Sirajganj** (`3.7482 m/s`) falls below `training_ws_min_ms` (`4.0616 m/s`) and sets `extrapolating: true`.
8. **Mandatory Disclaimer:** Every yield, ML, resource, summary, ranking, and what-if endpoint returns `"disclaimer": "demo screening data, not bankable"`.

---

## 7. Shared Postman Collection & Automated Verification

### 7.1 Shared Postman Rules

- Collection: `docs/postman/postman_collection.json`
- Environment: `docs/postman/postman_env.json` (`AEOLUS local`)
- **Shared workflow:** Before editing Postman files, `git fetch origin` and merge `origin/main` into your branch. Pallab owns `"Pallab - features"`; Shadman owns `"Shadman - tests"`. Never edit, reformat, or reorder another owner's folders, and never hardcode tokens or passwords.

### 7.2 Automated Tests & Linting

Tests always target the isolated local `aeolus_test` database in Docker (never `DATABASE_URL`/Neon):

```powershell
docker compose run --rm api pytest
docker compose run --rm api ruff check app tests scripts
```
