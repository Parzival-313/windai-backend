# AEOLUS API Contract — Expansion Features (PB1–PB4)

Verified against the live FastAPI `/openapi.json` schema (`create_app().openapi()`).
All expansion endpoints follow the screening `snake_case` JSON convention and return the standard error envelope:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable message",
    "details": {}
  }
}
```

---

## 1. LangGraph Advisor — `POST /api/v1/advisor` (PB1–PB3)

- **Added in:** PB1 (`feat/advisor-technical`), extended in PB2 (`feat/advisor-financial`) and PB3 (`feat/advisor-reporting`)
- **Auth:** Required — `Authorization: Bearer <accessToken>` (`HTTPBearer` / `CurrentUser`). Missing/invalid token returns `401 NOT_AUTHENTICATED`.
- **Rate limit:** `CHAT_RATE_LIMIT` (default `20/minute` per IP, `429 RATE_LIMITED` with `Retry-After: 60`).
- **Scope note (PB3):** This step delivers the full advisor workflow (`START -> understand -> technical -> financial -> compare -> report`).
  - `sites[].financial` is populated (PB2).
  - Top-level `report` is now populated with deterministic structured sections and used as the sole input for the bilingual (`en`/`bn`) LLM narrative in `answer` (PB3).
  - Existing `POST /api/v1/chat`, `POST /api/v1/chat/stream`, and `POST /api/v1/sites/{site_id}/summary` remain unchanged.

### Request Body (`AdvisorIn`, `application/json`, `additionalProperties: false`)

| Field | Type | Required | Constraints / Notes |
|---|---|---|---|
| `question` | `string` | Yes | Stripped non-empty, `minLength: 1`, `maxLength: 1000`. Blank-only strings fail `422 VALIDATION_ERROR`. |
| `site_ids` | `list[uuid] \| null` | No | Up to `5` site UUIDs (`maxItems: 5`). Duplicates are deduplicated preserving order; `[]` is treated as `null`. If provided, LLM call #1 (site selection) is **skipped** (`understand.select_sites` has `status: "skipped"`). |
| `language` | `"en" \| "bn" \| null` | No | Optional response language override. When omitted, detected from the question (Bangla script → `"bn"`, otherwise `"en"`). |
| `assumptions` | `FinancialAssumptionsOverride \| null` | No | Optional partial overrides (`additionalProperties: false`). Any omitted field falls back to `app/data/financial_assumptions.json`. |

#### `assumptions` (`FinancialAssumptionsOverride`, all fields optional)

| Field | Type | Bounds | Default (`app/data/financial_assumptions.json`) |
|---|---|---|---|
| `capex_bdt_per_mw` | `number \| null` | `> 0`, `<= 2000000000` | `180000000.0` |
| `fixed_opex_bdt_per_mw_year` | `number \| null` | `>= 0`, `<= 500000000` | `4500000.0` |
| `variable_opex_bdt_per_mwh` | `number \| null` | `>= 0`, `<= 500000` | `0.0` |
| `tariff_bdt_per_mwh` | `number \| null` | `>= 0`, `<= 500000` | `12000.0` |
| `discount_rate` | `number \| null` | `>= 0`, `<= 1` | `0.1` |
| `project_life_years` | `integer \| null` | `>= 1`, `<= 40` | `20` |
| `degradation_per_year` | `number \| null` | `>= 0`, `<= 0.05` | `0.005` |

All defaults are labelled `"illustrative assumption, not Bangladesh market data"`.

Example request (with `site_ids` and `assumptions` override):
```json
{
  "question": "Summarize the technical wind resource, physics vs ML yield, and LCOE/NPV for this site.",
  "site_ids": ["11111111-1111-1111-1111-111111111111"],
  "language": "en",
  "assumptions": {
    "tariff_bdt_per_mwh": 14000
  }
}
```

### Response Body (`200 OK`, `AdvisorOut`)

| Field | Type | Description |
|---|---|---|
| `answer` | `string` | Grounded LLM explanation generated strictly from fetched/calculated numbers and caveats (at most 2 LLM calls per request). |
| `language` | `"en" \| "bn"` | Resolved output language. |
| `sites` | `list[AdvisorSiteOut]` | Evaluated sites containing `technical` and `financial` blocks. |
| `ranking` | `list[AdvisorRankingRowOut]` | Sites ranked descending by `physics_cf` (`sort_metric: "physics_cf"`). For a single site, returns 1 row (`rank: 1`, `total: 1`, `note: "single site, no comparison"`). |
| `report` | `AdvisorReportOut` | Deterministic structured report (`language`, `sections[]`, `disclaimer`) built strictly from real fetched/calculated data. |
| `actions` | `list[AdvisorActionOut]` | Real calls/steps executed during the request (`kind`: `"llm" \| "service" \| "node"`, `status`: `"completed" \| "failed" \| "skipped"`, `summary`, `duration_ms`), including `financial.evaluate_site`, `report.build_sections`, and `report.generate_narrative`. |
| `sources` | `list[string]` | Deduplicated data/model source paths used (e.g. `app/data/reference_sites.json`, `app/physics/aep.py`, `app/data/ml_correction.json`, `app/data/financial_assumptions.json`). |
| `disclaimer` | `string` | Always `"demo screening data, not bankable"`. |

#### `sites[]` (`AdvisorSiteOut`)

- `site_id`: `uuid`
- `name`: `string`
- `extrapolating`: `boolean` — `true` when site `mean_ws_ms` is outside the 30-site US ML training range (`4.0616`–`7.2996` m/s, e.g. Sirajganj).
- `technical` (`AdvisorTechnicalOut`):
  - `resource` (`AdvisorResourceOut`): `mean_ws_ms`, `weibull_k`, `weibull_a`, `dominant_dir_deg`, `air_density`, `matched_reference` (`{code, name, state, distance_m}`)
  - `physics` (`AdvisorPhysicsOut`): `aep_mwh`, `capacity_factor`, `turbine_class_id`, `n_turbines`, `rated_power_kw`
  - `ml` (`AdvisorMLOut`): `aep_mwh`, `capacity_factor`, `correction_factor`, `range_cf` (`{low, high}`), `caveat`
- `financial` (`AdvisorFinancialOut | null`):
  - `currency`: `"BDT"`
  - `capacity_mw`: `number` (`(n_turbines * rated_power_kw) / 1000.0`)
  - `physics` (`FinancialScenarioOut`): `lcoe_bdt_per_mwh` (`number | null`), `npv_bdt` (`number`), `lcoe_note` (`string | null`), `scenario_label` (`"conservative physics screening estimate"`)
  - `ml` (`FinancialScenarioOut`): `lcoe_bdt_per_mwh` (`number | null`), `npv_bdt` (`number`), `lcoe_note` (`string | null`), `scenario_label` (`"ML upper-range scenario (not a prediction)"`)
  - `assumptions` (`FinancialAssumptions`): echoed resolved 7 inputs used in the calculation
  - `assumption_label`: `"illustrative assumption, not Bangladesh market data"`
  - `ml_caveat`: `"ML-based financial figures are an upper-range screening scenario built on placeholder assumptions, not a prediction or bankable forecast."`
  - `disclaimer`: `"demo screening data, not bankable"`
  - Note: If `aep_mwh <= 0` (e.g. `0` turbines), `lcoe_bdt_per_mwh` is `null` with an explanatory `lcoe_note`. No IRR or DSCR is included.

#### `ranking[]` (`AdvisorRankingRowOut`)

- `rank`: `integer` (`1..total`)
- `total`: `integer`
- `site_id`: `uuid`
- `name`: `string`
- `sort_metric`: `"physics_cf"` (always explicitly named; descending by `physics_cf`, tie-broken by `mean_ws_ms` desc, `name`, `site_id`)
- `physics_aep_mwh`: `number`
- `physics_cf`: `number`
- `ml_aep_mwh`: `number`
- `ml_cf`: `number`
- `ml_correction_factor`: `number`
- `extrapolating`: `boolean`
- `note`: `string | null` (`"single site, no comparison"` when exactly 1 site is evaluated, otherwise `null`)

#### `report` (`AdvisorReportOut`)

- `language`: `"en" | "bn"`
- `sections`: `list[AdvisorReportSectionOut]` — ordered list of `{key, title, data}` objects. Sections are emitted **only** when their underlying data exists (no empty placeholders and no invented `P50`/`P75`/`P90`, `IRR`, or `DSCR`):
  - `site_overview`: `{site_count, sites: [{site_id, name, turbine_class_id, n_turbines, rated_power_kw, capacity_mw, extrapolating}]}` (omitted if no sites evaluated)
  - `wind_resource`: `{sites: [{site_id, name, mean_ws_ms, weibull_k, weibull_a, dominant_dir_deg, air_density, matched_reference}]}` (omitted if no resource data)
  - `yield_comparison`: `{sites: [{site_id, name, extrapolating, physics, ml}], note, ranking?}` (omitted if no yield data)
  - `financial`: `{currency: "BDT", assumption_label, ml_caveat, assumptions, sites: [{site_id, name, extrapolating, capacity_mw, physics, ml}]}` (omitted if no site has financial results)
  - `forecast`: `{sites: [...]}` (omitted in v1 because PB4 forecast is independent of the advisor)
  - `data_sources`: `{sources: [...]}` (omitted if `sources` is empty)
  - `limitations`: `{items: [...], extrapolating_sites?: [...], failed_actions?: [{name, summary}]}` (always included)
  - `disclaimer`: `{text: "demo screening data, not bankable"}` (always included)
- `disclaimer`: `"demo screening data, not bankable"`

### Error Responses

| HTTP Status | `error.code` | Cause |
|---|---|---|
| `401` | `NOT_AUTHENTICATED` | Missing or invalid Bearer access token |
| `422` | `VALIDATION_ERROR` | Blank/`>1000` char `question`, `>5` `site_ids`, invalid UUID/language, or unknown extra field |
| `429` | `RATE_LIMITED` | Exceeded `CHAT_RATE_LIMIT` (`Retry-After: 60`) |
| `502` | `CHAT_UNAVAILABLE` | Non-retryable upstream Groq error (e.g. invalid API key / bad request) |
| `503` | `CHAT_UNAVAILABLE` | `GROQ_API_KEY` not configured, `GROQ_MODELS` empty, or all fallback models failed |

Partial per-site failures (e.g. unknown/other-user `site_id` or a per-site service failure while other sites succeed) return `200 OK` with the failed step recorded in `actions[]` (`status: "failed"`).

---

## 2. Site Wind Forecast — `GET /api/v1/sites/{site_id}/forecast` (PB4)

- **Added in:** PB4 (`feat/wind-forecast`)
- **Auth:** Required — `Authorization: Bearer <accessToken>` (`HTTPBearer` / `CurrentUser`). Missing/invalid token returns `401 NOT_AUTHENTICATED`.
- **Ownership:** Owner-scoped (`404 SITE_NOT_FOUND` for unknown or another user's site).
- **Isolation (v1):** Independent of `POST /api/v1/advisor`; not wired into the advisor graph in v1.
- **Weather provider & attribution:** External Open-Meteo Weather Forecast API (`https://api.open-meteo.com/v1/forecast`, CC BY 4.0 non-commercial terms, `wind_speed_unit=ms`, `timezone=GMT`, `timeout=5.0s`), not a trained AEOLUS forecast model.

### Path & Query Parameters

| Parameter | Location | Type | Required | Default | Constraints / Notes |
|---|---|---|---|---|---|
| `site_id` | path | `string (uuid)` | Yes | — | Target site UUID |
| `hours` | query | `integer` | No | `24` | Allowed values: `24`, `48`, `72` (`422 VALIDATION_ERROR` otherwise) |

### Height Selection Rule (No Silent Vertical Shear Scaling)

Open-Meteo's `/v1/forecast` hourly documentation provides wind speed & direction at **`10`, `80`, `120`, and `180` m** above ground (`wind_speed_{h}m`, `wind_direction_{h}m`). AEOLUS selects the nearest documented height (`wind_height_m`) without applying vertical wind-shear scaling:

| Turbine Class | `hub_height_m` | Selected `wind_height_m` | `height_difference_m` (`wind - hub`) |
|---|---|---|---|
| `g36` | `90` | `80` | `-10.0` |
| `g45` | `105` | `120` | `+15.0` |
| `g62` | `125` | `120` | `-5.0` |

### Response Body (`200 OK`, `SiteForecastOut`)

| Field | Type | Description |
|---|---|---|
| `site_id` | `string (uuid)` | Site UUID |
| `forecast_source` | `string` | Provider attribution (`Open-Meteo Weather Forecast API (CC BY 4.0, external weather model — not an AEOLUS trained model)`) |
| `generated_at` | `string (date-time)` | UTC timestamp when the weather forecast payload was fetched |
| `forecast_hours` | `24 \| 48 \| 72` | Requested forecast window in hours |
| `wind_height_m` | `integer` | Open-Meteo height actually queried (`10`, `80`, `120`, or `180`) |
| `hub_height_m` | `integer` | Site turbine class hub height in metres |
| `height_difference_m` | `number` | `wind_height_m - hub_height_m` |
| `turbine_class_id` | `string` | Site turbine class ID (e.g. `"g36"`) |
| `n_turbines` | `integer` | Number of placed turbines on the site |
| `rated_capacity_kw` | `number` | `n_turbines * cls.rated_kw` |
| `assumptions` | `list[string]` | Explicit notes on height difference (no shear scaling), power-curve conversion, Open-Meteo CC BY 4.0 attribution, and stale-cache fallback if `stale=true` |
| `series` | `list[ForecastPointOut]` | Hourly forecast points of length `forecast_hours` |
| `total_estimated_energy_kwh` | `number` | Sum of `interval_energy_kwh` across `series` |
| `estimated_capacity_factor` | `number \| null` | `total_estimated_energy_kwh / (rated_capacity_kw * len(series))`, or `null` when `rated_capacity_kw <= 0` (e.g. `0` turbines) |
| `stale` | `boolean` | `false` on fresh provider fetch or fresh Redis cache hit; `true` when serving stale Redis cache after provider failure |
| `disclaimer` | `string` | Always `"demo screening data, not bankable"` |

#### `series[]` (`ForecastPointOut`)

| Field | Type | Description |
|---|---|---|
| `timestamp` | `string` | UTC ISO-8601 timestamp (e.g. `"2026-12-15T00:00:00Z"`) |
| `wind_speed_ms` | `number` | Forecast wind speed at `wind_height_m` in m/s |
| `wind_direction_deg` | `number \| null` | Forecast wind direction at `wind_height_m` in degrees |
| `estimated_power_kw` | `number` | `power_kw(cls, wind_speed_ms) * n_turbines` |
| `interval_energy_kwh` | `number` | Expected 1-hour interval energy (`estimated_power_kw * 1 h`) |

### Caching & Error Responses

- **Redis cache:** Raw weather series cached by `(lat, lon, wind_height_m, hours)` with fresh TTL (`1800` s default) and stale fallback TTL (`86400` s default). If Open-Meteo fails and stale cache exists, returns `200 OK` with `stale: true` and the original `generated_at`. If Redis itself is unreachable, requests fall back directly to Open-Meteo without crashing.

| HTTP Status | `error.code` | Cause |
|---|---|---|
| `401` | `NOT_AUTHENTICATED` | Missing or invalid Bearer access token |
| `404` | `SITE_NOT_FOUND` | Unknown `site_id` or site owned by another user |
| `422` | `VALIDATION_ERROR` | Invalid `site_id` UUID or `hours` not in `{24, 48, 72}` |
| `422` | `FORECAST_MISSING_COORDINATES` | Site is missing valid WGS84 coordinates |
| `422` | `FORECAST_MISSING_POWER_CURVE` | Site is missing a valid turbine class power curve |
| `503` | `FORECAST_UNAVAILABLE` | Open-Meteo failed/timed out and no stale cache entry exists |

---

## Operational Memory Logs (Render Free Tier)

The API emits two JSON-lines stdlib memory logs (`msg: "process memory"`):
- At startup (`lifespan`): `{"msg": "process memory", "phase": "startup", "rss_mb": ..., "peak_rss_mb": ...}`
- Once after the first `POST /api/v1/advisor` call completes: `{"msg": "process memory", "phase": "first_advisor_call", "rss_mb": ..., "peak_rss_mb": ...}`

In the Render dashboard, open the service **Logs** tab and filter for `"process memory"` to read both `startup` and `first_advisor_call` RSS values in MiB.
