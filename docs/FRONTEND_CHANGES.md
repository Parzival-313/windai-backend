# AEOLUS Frontend Integration Checklist (Vercel Repo: `windai-frontend`)

> **History.** The frontend is now the `frontend/` folder of this repository and these steps are done.

Concrete checklist of UI, API-client, and state changes needed in `windai-frontend` (`AeolusAi.html` / `https://aeolusai.vercel.app`) to integrate backend steps **P1–P8**.

> **Important Convention Note:** Existing Auth, Turbine Classes, and Sites CRUD endpoints use `camelCase` JSON (`accessToken`, `layoutDir`, `layoutInfo`), whereas all P2–P8 screening/ML/summary/RAG/ranking/what-if endpoints and `ChatIn.site_id` use **`snake_case`** JSON. Handle both explicitly in the frontend API client.

---

## 1. Cross-Cutting API Client, Auth & Error Handling

- [ ] **Bearer Auth & Token Refresh:** Attach `Authorization: Bearer <accessToken>` on every `/api/v1/*` request except `POST /api/v1/auth/login` and `POST /api/v1/auth/refresh`. On `401` (`TOKEN_EXPIRED`), call `POST /api/v1/auth/refresh` with `{"refreshToken": ...}`, update `sessionStorage`, and retry once; on failure, clear session and prompt login.
- [ ] **Unified Error Parsing:** Parse backend errors via `payload?.error?.code` and `payload?.error?.message`:
  - `422 VALIDATION_ERROR`: surface `payload.error.details.fields[]` inline.
  - `429 RATE_LIMITED`: show cooldown notice respecting `Retry-After: 60`.
  - `502` / `503 CHAT_UNAVAILABLE`: show "AI assistant / summary temporarily unavailable" without crashing the site view.
  - `503 RAG_UNAVAILABLE`: show "Documentation search unavailable (`GEMINI_API_KEY` not configured)" while keeping the rest of the app functional.
- [ ] **Render Free-Plan Cold Start State:** Display a friendly "Waking backend service (~30–60s)…" loading indicator when the first request after 15+ minutes of idle time is pending.

---

## 2. Seeded Bangladesh Sites & Reference Sites Explorer (`GET /api/v1/sites`, `GET /api/v1/reference-sites`)

- [ ] **Handle All 10 Seeded BD Sites:** `python -m app.cli seed-sites` now seeds all **10 Bangladesh screening sites** (not only Cox's Bazar). Ensure the site switcher/map handles 10+ sites cleanly and renders `site.warnings[]` (e.g., `OUTSIDE_STUDY_REGION` on `Sirajganj` at `24.45°N`).
- [ ] **Optional Reference Sites Browser (`GET /api/v1/reference-sites?state=BD`):**
  - Fetch `GET /api/v1/reference-sites` (or `?state=BD` for the 10 BD rows).
  - Display `sites[]` (`code`, `name`, `state`, `is_labelled`, `mean_ws_ms`, `weibull_a`, `weibull_k`, `air_density`, `physics_cf`, `actual_cf`).
  - Render `actual_cf === null` as "Unlabelled (no measured generation)" for BD rows (`is_labelled === false`).
  - Always display `disclaimer` (`"demo screening data, not bankable"`).

---

## 3. Site Wind Resource Panel (`GET /api/v1/sites/{id}/resource`)

- [ ] **Replace Placeholder Climatology:** Fetch `GET /api/v1/sites/{siteId}/resource` whenever a saved site is selected or its `lat`/`lon` changes (`PATCH /api/v1/sites/{siteId}`).
- [ ] **Render Nearest-Reference Metadata & Parameters:**
  - Show `matched_reference.name` (`code`, `state`) and `matched_reference.distance_m` (convert to km when ≥ 1000 m) so users know which ERA5 reference point supplies the parameters.
  - Display `weibull_a` (m/s), `weibull_k`, `mean_ws_ms` (m/s), `dominant_dir_deg` (°), `air_density` (kg/m³), `monthly_std_ms` (m/s), and `quarterly_mean_ws` (`q1`, `q2`, `q3`, `q4`).
  - Keep the existing 48-hour live Open-Meteo forecast clearly separated from this long-term screening resource panel.
  - Display `disclaimer` (`"demo screening data, not bankable"`).

---

## 4. Physics Yield Panel (`GET /api/v1/sites/{id}/yield`)

- [ ] **Fetch & Refresh Physics Screening Yield:** Call `GET /api/v1/sites/{siteId}/yield` on site load and re-fetch after `PATCH` (turbine class/count/location change), `PUT /turbines`, or `POST /layout/generate`.
- [ ] **Render Conservative Baseline Metrics:**
  - Display `physics_aep_mwh` (MWh/year), `physics_cf` (convert fraction `0..1` to `%` for display), `n_turbines`, `rated_power_kw`, `turbine_class_id`, and `matched_reference.name`.
  - Label clearly as **"Physics Screening Yield (Conservative Lower Estimate)"**.
  - Handle `n_turbines === 0`: `physics_aep_mwh` is `0.0` while `physics_cf` reflects per-turbine screening performance.
  - Display `disclaimer` (`"demo screening data, not bankable"`).

---

## 5. ML-Corrected Yield, `extrapolating` Warning & `disclaimer` UI (`GET /api/v1/sites/{id}/yield/ml`)

- [ ] **Always Show Physics & ML Side-by-Side:** Fetch `GET /api/v1/sites/{siteId}/yield/ml` alongside (or instead of duplicate call to) `/yield`.
- [ ] **Render ML Upper-Range Scenario Fields:**
  - Show `physics_cf` & `physics_aep_mwh` (lower conservative baseline) next to `corrected_cf` & `corrected_aep_mwh` (upper-range scenario), `factor` (e.g., `2.19×`–`3.70×`), and uncertainty band `range_cf.low` – `range_cf.high` (display as `%`).
  - Show model provenance from `model`: `trained_on` (`30` US farms), `physics_mae_cf`, `loo_mae_cf`, and render `caveat`.
- [ ] **Prominent `extrapolating` Warning Badge:**
  - When `extrapolating === true` (e.g., `Sirajganj` at `3.75 m/s`, below the US training minimum `4.06 m/s`), render a high-visibility warning banner/badge explaining that `mean_ws_ms` is outside the US training wind-speed range.
- [ ] **Mandatory Disclaimer Banner:** Render `disclaimer` (`"demo screening data, not bankable"`) prominently in the yield card and never label ML outputs as bankable or P50/P90 predictions.

---

## 6. Site-Aware Chat (`POST /api/v1/chat` & `POST /api/v1/chat/stream`)

- [ ] **Send Active `site_id`:** When a saved backend site is selected, include `"site_id": activeSite.id` in the JSON body alongside `"messages"`. Omit `site_id` (or send `null`) when no saved site is active (e.g., signed-out demo mode).
- [ ] **Preserve SSE Parser & Tool-Round Latency UX:**
  - Keep existing `POST /api/v1/chat/stream` SSE handling for `{"type": "thinking", "text": ...}`, `{"type": "token", "text": ...}`, `{"type": "error", "text": ...}`, and `data: [DONE]`.
  - Allow slightly longer initial wait before the first `token` when the backend runs up to 4 Groq tool rounds (`list_sites`, `get_resource`, `get_yield`, `get_yield_ml`, `list_turbine_classes`, `rank_bd_sites`, `simulate_what_if`) plus RAG context retrieval; show a "Checking site data…" status indicator until tokens stream.
- [ ] **Keep Client-Side History Sync:** Continue sending the full `messages` array (`role`: `"user" | "assistant"`) since chat history is stateless on the server.

---

## 7. Bilingual AI Executive Summary (`POST /api/v1/sites/{id}/summary`)

- [ ] **Add Language Toggle (`en` / `bn`):** Add an **English / বাংলা** toggle that sends `POST /api/v1/sites/{siteId}/summary` with body `{"language": "en"}` or `{"language": "bn"}`.
- [ ] **Render Summary Response & Guardrails:**
  - Display `summary` (ensure UTF-8 font support for Bengali script `বাংলা`), `model_used` badge, and every item in `warnings[]`.
  - Optionally hydrate or cross-check `resource`, `physics_yield`, and `ml_yield` cards from the response payload so numbers stay consistent.
  - Display `disclaimer` (`"demo screening data, not bankable"`).
  - Respect `20/minute` rate limit (`429`) and handle `502`/`503 CHAT_UNAVAILABLE` gracefully.

---

## 8. RAG Documentation Search (`GET /api/v1/docs/search`)

- [ ] **Add Methodology & Caveats Search UI:** Provide a search box/drawer calling `GET /api/v1/docs/search?q=<encoded_query>&limit=4`.
- [ ] **Render Retrieved Chunks:**
  - Display `results[]` cards showing `source` (e.g., `05_data_notes_and_caveats.md`), `score` (cosine similarity), and markdown `content` rendered cleanly (`marked` + `DOMPurify`).
  - Handle empty `results` (before `ingest-docs` has run) and `503 RAG_UNAVAILABLE` (`GEMINI_API_KEY` not configured) without blocking other tabs.

---

## 9. Bangladesh Reference Site Ranking (`GET /api/v1/reference-sites/rank`)

- [ ] **Add BD Ranking Comparison View:** Call `GET /api/v1/reference-sites/rank?sort_by=<metric>&turbine_class_id=<class>` with controls for:
  - `sort_by`: `physics_cf` (default), `corrected_cf`, `mean_ws_ms`, `physics_aep_mwh`, `corrected_aep_mwh`.
  - `turbine_class_id`: `g36` (default), `g45`, `g62` (populated from `GET /api/v1/turbine-classes`).
- [ ] **Render Ranked Table / Cards (`count = 10`):**
  - Columns: `rank` (1–10), `name` (`code`), `mean_ws_ms`, `physics_cf` / `physics_aep_mwh`, `corrected_cf` / `corrected_aep_mwh`, `range_cf` (`low`–`high`), `factor`, and an **`extrapolating` warning badge** where `extrapolating === true` (Sirajganj).
  - Display `caveat`, `model` summary, and `disclaimer` (`"demo screening data, not bankable"`).

---

## 10. Non-Mutating What-If Simulator (`POST /api/v1/sites/{id}/what-if`)

- [ ] **Add Non-Mutating Preview Controls:** Provide temporary slider/input controls on the site view for `count` (`1..80`) and optional `turbine_class_id` (`g36` | `g45` | `g62`), posting `{"count": <int>, "turbine_class_id": <str|null>}` to `POST /api/v1/sites/{siteId}/what-if`.
- [ ] **Render Baseline vs. Scenario Comparison:**
  - Label clearly as **"Preview only — saved site layout is unchanged"**.
  - Compare `baseline` vs. `scenario` (`n_turbines`, `turbine_class_id`, `installed_capacity_mw`, `physics_aep_mwh`, `physics_cf`, `corrected_aep_mwh`, `corrected_cf`, `range_cf`).
  - Render `delta` (`n_turbines`, `installed_capacity_mw`, `physics_aep_mwh`, `corrected_aep_mwh`, `physics_aep_pct_change`, `corrected_aep_pct_change`). **Guard against `null` percentages** (`physics_aep_pct_change === null` / `corrected_aep_pct_change === null` when baseline has `0` turbines, e.g. display `"N/A"`).
  - Show `extrapolating` warning if `true`, `caveat`, and `disclaimer` (`"demo screening data, not bankable"`).
  - Optional **"Apply Scenario to Site"** button: explicitly call `PATCH /api/v1/sites/{siteId}` with `{count, model}` only when the user confirms saving.
