# AEOLUS (WindAI) — Pallab's Progress Log

Reference plan: `docs/PLAN_PALLAB.md`. (Do not edit `docs/PLAN_SHADMAN.md`.)

## Step Checklist (P1–P9)
- [x] **P1** — Plan/progress files + `"Pallab - features"` Postman folder + `scripts/prepare_data.py` -> `app/data/reference_sites.json` & `app/data/ml_correction.json`
- [ ] **P2** — Seed the 10 BD sites, `GET /api/v1/reference-sites`, `GET /api/v1/sites/{id}/resource`
- [ ] **P3** — `app/physics/yield.py` + `GET /api/v1/sites/{id}/yield`, tested against the table
- [ ] **P4** — ML correction service + `GET /api/v1/sites/{id}/yield/ml`
- [ ] **P5** — Site-aware chat with Groq tool calling
- [ ] **P6** — AI summary endpoint (`POST /api/v1/sites/{id}/summary`)
- [ ] **P7** — RAG (`rag_docs/*.md`, `pgvector` migration, `ingest-docs` CLI, `GET /api/v1/docs/search`, chat hookup)
- [ ] **P8** — Stretch features (B1 rank BD sites, then B3 Bangla summary or B2 what-if turbine count)
- [ ] **P9** — Finalize team manual, verify shared Postman collection & env, list frontend changes needed

## Manual Tasks Checklist (Pallab Only)
- [ ] Rotate leaked keys
- [ ] Set up GitHub collaborator and branch protection rules
- [ ] Push step branches (`git push -u origin <branch>`) — never push directly to `main`
- [ ] Merge `origin/main` into step branch and open/merge pull requests
- [ ] Obtain free-tier Gemini API key (`GEMINI_API_KEY`) for P7 embeddings
- [ ] Set Render environment variables (including `GEMINI_API_KEY` when P7 lands)

## Decisions and Findings
- **Branching:** Created step branch `feat/p1-data-prep` from `origin/main` (`d8d8a80`).
- **Gitignore:** Confirmed `.gitignore` ignores `data/*` (except `!data/.gitkeep`), `/data/raw/` (added by Pallab), and `.env`/`.env.*` (except `!.env.example`). Verified with `git check-ignore -v` on `data/raw/training_table.csv` and `data/raw/training_table_log.json`.
- **Tooling:** Confirmed `uv` (`0.13.10`) and `docker` are available on the host.
- **Postman:** Shared collection `docs/postman/postman_collection.json` did not yet contain `"Pallab - features"`; added it as an empty folder at the end of top-level `item` without modifying any existing folders. No endpoint requests or environment variables added in P1 (`docs/postman/postman_env.json` unchanged — no Postman change).
- **CSV Schema & Data Prep (`scripts/prepare_data.py`):** Verified `data/raw/training_table.csv` has 40 rows × 26 columns (`30` US labelled rows, `10` BD unlabelled rows; no nulls). Mapped exact columns (dropping corrupted `region` per Trap 2; setting `actual_aep_mwh`, `actual_cf`, `correction_factor` to `null` for `state == "BD"` per Trap 1; deriving `physics_cf = physics_aep_mwh / (plant_capacity_mw * 8760)`).
- **ML Correction Benchmarks (`app/data/ml_correction.json`):** `trained_on=30`, `total_reference_sites=40`, `intercept=2.781373`, `coefficient=-0.393236`, `physics_mae_cf=0.102236`, `loo_mae_cf=0.061915`, `training_ws_min_ms=4.0616`, `training_ws_max_ms=7.2996` (confirming `sirajganj` at `3.7482 m/s` is below training min).

## Open Questions
- None currently open for P1; proceed to P2.

## Last Step Summary
- **P1 (completed):** Created `docs/PLAN_PALLAB.md`, `docs/PROGRESS_PALLAB.md`, `"Pallab - features"` Postman folder, `scripts/prepare_data.py`, `app/data/reference_sites.json` (40 entries, 30 labelled), `app/data/ml_correction.json`, and `tests/test_prepared_data.py`. Passed `uv run --with pandas --with scikit-learn python scripts/prepare_data.py` and `docker compose run --rm api pytest`.
