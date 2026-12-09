# AEOLUS (WindAI) — Pallab's Backend Plan

## Context & Team Split
- **Project:** AEOLUS (WindAI) — FastAPI + PostgreSQL/PostGIS + Redis + Celery backend (Python 3.12, SQLAlchemy 2, Alembic, `uv`, Docker Compose).
- **Deployment:** Render (free plan, ~512 MB RAM) + Neon Postgres. Frontend is a separate repo (Vercel).
- **Team:**
  - **Pallab:** Backend developer (owns `docs/PLAN_PALLAB.md` and `docs/PROGRESS_PALLAB.md`).
  - **Shadman:** Owns the MCP server and Postman tests (has his own `docs/PLAN_SHADMAN.md`; **never edit `docs/PLAN_SHADMAN.md`**).
- **Constraints:** 60 hours total, zero-dollar budget, contest mini-submission.

---

## STANDING RULES (apply to every step, forever)
1. **Secrets & raw data:** Never read, print, edit, or commit `.env` or any secret. Never commit `data/raw/`.
2. **Runtime budget & dependencies:** No paid services. No `scikit-learn`, `pandas`, or `torch` in the server runtime (training scripts run offline with `uv run --with ...`). The server has about 512 MB RAM.
3. **Architecture pattern:** Follow the existing pattern: routes in `app/api/routers/`, logic in `app/services/`, shapes in `app/schemas/`, registered in `app/main.py`.
4. **Tests:** Every step adds or updates pytest tests and they must pass (`docker compose run --rm api pytest`).
5. **POSTMAN IS ONE SHARED COLLECTION:** Shadman and Pallab both edit the same two files, `docs/postman/postman_collection.json` and `docs/postman/postman_env.json`, each on their own git branch.
   - Do **not** create a second collection or environment.
   - Put Pallab's requests in a folder named `"Pallab - features"` and never edit, reformat, or reorder Shadman's folder (`"Shadman - tests"`) or the existing folders.
   - Before editing Postman files, run `git fetch origin` and merge `origin/main` into the current branch so edits start from the latest version.
   - Keep the JSON formatting identical to the existing file (same indentation, no reordering of keys).
   - Every new or changed endpoint gets a request with test scripts (status check plus field checks), and every new variable goes into `docs/postman/postman_env.json`.
   - Never hardcode tokens or passwords.
   - If a step changes no endpoint, explicitly state `"no Postman change"`.
6. **Disclaimer field:** Every API response that shows yield or ML results must include a `disclaimer` field: `"demo screening data, not bankable"`.
7. **No guessing:** If something is unknown, ask Pallab before building. Do not guess column names, field names, or library APIs. Check the installed library's docs for version-specific calls (`pgvector`, Gemini embeddings, Groq tool calling).
8. **Git workflow:** Work one step at a time, on a git branch named for the step. Never push to `main`. Do not run `git push`; tell Pallab the commands instead (including merging `origin/main` into the branch before opening a pull request).

---

## PROJECT FACTS
- **Raw Data:** `data/raw/training_table.csv` (40 rows, 26 columns) and `data/raw/training_table_log.json`. Pallab will place them; first print the CSV header and first 3 rows and show Pallab, and map real column names. Do not assume names.
- **Rows breakdown:**
  - **30 rows:** US wind farms with measured output (`actual_aep_mwh`, `actual_cf`).
  - **10 rows:** Bangladesh sites (`state == BD`): `bob_north`, `chittagong_coast`, `cox_bazar`, `feni_coastal`, `hatiya_island`, `kutubdia_island`, `sandwip_offshore`, `sirajganj`, `st_martins`, `teknaf`.
- **Trap 1:** For the 10 BD rows, `actual_aep_mwh` equals `physics_aep_mwh` and `correction_factor` is `1.0`. They are **NOT** real labels. Train only on the 30 US rows (`is_labelled = state != BD`).
- **Trap 2:** The `region` column is wrong (34 rows say `bangladesh`, including US plants). Ignore it; use `state`.
- **Trap 3:** Physics underestimates many US sites; `correction_factor` correlates about `-0.90` with ERA5 mean wind speed.
- **Validation benchmark:** Leave-one-out on the 30 US rows gives capacity-factor MAE of about `0.102` for physics only and about `0.062` for a regression of `log(correction_factor)` on `era5_mean_ws`. Applied to Bangladesh, the correction multiplies output `2.2` to `3.7` times (Cox's Bazar about `0.078` to about `0.23`), so it is an upper-range scenario learned from US sites, not a prediction. Sirajganj (`3.75 m/s`) is below the training minimum (`4.06 m/s`) so it must be flagged `extrapolating`. The app always shows physics and ML-corrected values together with a warning.
- **Physics model to build** (backend so far used dummy data):
  `AEP = n_turbines * integral(power_curve * weibull_pdf, 0..35 m/s, step 0.1) * 8760 h * (air_density / 1.225)`
  Pallab's check with a generic curve (cut-in `3.5`, rated `11`, cut-out `25` m/s) matched the table's `physics_aep_mwh` within about `3%`. If tests show more than `10%` error, tune the curve and tell Pallab.
- **Existing endpoints:** `/api/v1` auth, `turbine-classes` (and `power-curve`), `sites` (CRUD, turbines, layout), `chat` (Groq, streamed, models tried in order).
- **Existing physics files:** `app/physics/geo.py`, `app/physics/js_trig.py`, `app/physics/layout.py`, `app/physics/power.py` (inspect before reusing).
- **Existing CLI:** `python -m app.cli create-admin` and `python -m app.cli seed-sites`.
- **Verified CSV Column Mapping (`data/raw/training_table.csv`, 40 rows × 26 cols) & Log Notes (`training_table_log.json`):**
  - `plant_code` -> `code`, `plant_name` -> `name`, `state` -> `state` (`is_labelled = state != "BD"`), `region` -> **IGNORED** (Trap 2).
  - Coordinates & plant sizing: `lat`, `lon`, `plant_capacity_mw`, `n_turbines`, `hub_height_m`, `rated_power_kw`.
  - Resource: `era5_weibull_A` -> `weibull_a`, `era5_weibull_k` -> `weibull_k`, `era5_mean_ws_ms` -> `mean_ws_ms`, `era5_dominant_dir` -> `dominant_dir_deg`, `era5_ws_q1..q4` -> `quarterly_mean_ws` (`q1..q4`), `era5_ws_monthly_std` -> `monthly_std_ms`, `mean_rho_kg_m3` -> `air_density`, `density_tier`.
  - Yield & labels: `physics_aep_mwh`, derived `physics_cf = physics_aep_mwh / (plant_capacity_mw * 8760.0)`, `actual_aep_mwh`, `actual_cf`, `correction_factor` (all three nulled for BD rows per Trap 1), `source`.
  - `training_table_log.json` lists 40 `processed`, 10 `physics_only` (the 10 BD rows), and 6 `skipped` US plants (`cf` out of range): `alta_wind_energy_57294` (`cf=28.985`), `manzana_wind_57484` (`cf=54.625`), `ocotillo_express_57514` (`cf=4.579`), `pryor_mountain_wind_59757` (`cf=6.447`), `solano_wind_7526` (`cf=6.187`), `windy_flats_wind_57159` (`cf=6.762`).
  - Generated artifacts: `app/data/reference_sites.json` (40 entries) and `app/data/ml_correction.json` (`model_type`, `feature`, `target`, `intercept`, `coefficient`, `trained_on`, `total_reference_sites`, `loo_mae_cf`, `physics_mae_cf`, `training_ws_min_ms`, `training_ws_max_ms`, `caveat`).

---

## FEATURES (`A` = must, `B` = stretch)
- **A1:** `scripts/prepare_data.py` -> `app/data/reference_sites.json` (all 40 rows) + `app/data/ml_correction.json` (`intercept`, `coefficient`, `trained_on`, `loo_mae_cf`, `physics_mae_cf`, training ws `min`/`max`).
- **A2:** `GET /api/v1/reference-sites` and `GET /api/v1/sites/{id}/resource` (nearest reference row via `geo.py`: `matched_reference{code, distance_m}`, `weibull_a`, `weibull_k`, `mean_ws_ms`, `dominant_dir_deg`, `quarterly_mean_ws`, `monthly_std_ms`, `air_density`, `disclaimer`).
- **A3:** `GET /api/v1/sites/{id}/yield` (`physics_aep_mwh`, `physics_cf`, `n_turbines`, `rated_power_kw`, `disclaimer`) via `app/physics/yield.py`.
- **A4:** `GET /api/v1/sites/{id}/yield/ml` (`physics_cf`, `corrected_cf`, `factor`, `range_cf`, `extrapolating`, `model{trained_on, loo_mae_cf, physics_mae_cf}`, `disclaimer`); pure-Python prediction, loads JSON once at startup.
- **A5:** Site-aware chat: Groq tool calling (`list_sites`, `get_resource`, `get_yield`, `get_yield_ml`, `list_turbine_classes`), tool loop up to 4 rounds, keep model fallback, always state physics is the lower value and ML is an upper scenario on a small demo dataset.
- **A6:** `POST /api/v1/sites/{id}/summary` `{language: en|bn}` using only supplied numbers.
- **A7:** RAG: `rag_docs/*.md` (8–10 short docs including a data-notes doc about the three traps, the 6 skipped US plants, and the US-to-Bangladesh caveat), Alembic migration (`CREATE EXTENSION vector;` `doc_chunks` with `vector(768)`), `ingest-docs` CLI, `GET /api/v1/docs/search?q=` (`source`, `content`, `score`), top 4 chunks added to chat prompt with source file names. Embeddings: `gemini-embedding-001` at `768` dimensions (free tier), key in `GEMINI_API_KEY`.
- **A8:** MCP is Shadman's job; keep service functions reusable so MCP tools can call them.
- **B1:** Rank the 10 Bangladesh sites (service + chat tool).
- **B2:** What-if turbine count.
- **B3:** Bangla summary.

---

## STEP LIST (do in order, one per prompt)
- **P1:** Plan/progress files + `scripts/prepare_data.py` and the two JSON files (`app/data/reference_sites.json`, `app/data/ml_correction.json`).
- **P2:** Seed the 10 BD sites, `GET /api/v1/reference-sites`, `GET /api/v1/sites/{id}/resource`.
- **P3:** `app/physics/yield.py` + `GET /api/v1/sites/{id}/yield`, tested against the table.
- **P4:** ML correction service + `GET /api/v1/sites/{id}/yield/ml`.
- **P5:** Site-aware chat with tool calling.
- **P6:** AI summary endpoint (`POST /api/v1/sites/{id}/summary`).
- **P7:** RAG (docs, migration, ingest, search, chat hookup).
- **P8:** Stretch: B1 then B3 or B2.
- **P9:** Final: update team manual, verify shared Postman collection and env are complete, list frontend changes needed.

---

## MANUAL TASKS (only Pallab can do)
- Rotate leaked keys.
- GitHub collaborator and branch protection rules.
- Pushing branches (`git push`).
- Merging pull requests (after merging `origin/main` into the step branch).
- Setting Render environment variables (including `GEMINI_API_KEY` for P7).
- Getting the free-tier Gemini API key (`GEMINI_API_KEY`).

---

## REQUIRED FINAL MESSAGE FORMAT (every step)
1. What you did and which files changed.
2. What Pallab must run or check manually, with exact commands.
3. What you could not verify or assumed.
4. A section titled `NEXT PROMPT` containing, inside one code block, a complete ready-to-paste prompt for the next step. That prompt must restate the STANDING RULES in full (including the shared-Postman rule), say which step it is, tell the agent to read `docs/PLAN_PALLAB.md` and `docs/PROGRESS_PALLAB.md` first, require updating `docs/PROGRESS_PALLAB.md` and the shared Postman collection and environment, and require the same final-message format including another `NEXT PROMPT`, so the chain continues until P9.
