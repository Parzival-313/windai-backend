# AEOLUS Backend — Curl Smoke Tests & Endpoint Reference

Copy-paste `curl` commands for every endpoint exposed by OpenAPI (`/openapi.json`) and every MCP Streamable HTTP step/tool at `/mcp`, plus how to run the automated smoke test script [`scripts/smoke_test.sh`](../scripts/smoke_test.sh).

> **Safety & Secrets:** Never read, print, or commit `.env`, passwords, or JWT tokens. All commands below use `$BASE`, `$TOKEN`, `$REFRESH_TOKEN`, `$COX_ID`, and `$SIRAJ_ID` shell placeholders. By default `scripts/smoke_test.sh` is **READ-ONLY (`WRITE=0`)** because local `.env` points to the live Neon database.

---

## 1. Running the Automated Smoke Test (`scripts/smoke_test.sh`)

### Set credentials for one Git Bash session (never stored on disk)

```bash
export SMOKE_EMAIL="your-admin-email@example.com"
read -rsp "SMOKE_PASSWORD: " SMOKE_PASSWORD; export SMOKE_PASSWORD; echo
```

### Run modes (in Git Bash on Windows)

```bash
# 1. Read-only smoke test against local API (default WRITE=0)
bash scripts/smoke_test.sh

# 2. Full response bodies printed for every call
VERBOSE=1 bash scripts/smoke_test.sh

# 3. Include mutating endpoints using a throwaway ZZ-SMOKE-* site (deleted afterwards)
WRITE=1 bash scripts/smoke_test.sh

# 4. Run against Render (generous 120s cold-start timeout on first request)
BASE=https://aeolus-api.onrender.com bash scripts/smoke_test.sh
```

---

## 2. Manual Session Setup (for running individual `curl` commands)

```bash
export BASE="http://localhost:8000"
export SMOKE_EMAIL="your-admin-email@example.com"
read -rsp "SMOKE_PASSWORD: " SMOKE_PASSWORD; export SMOKE_PASSWORD; echo

# Log in once and export TOKEN / REFRESH_TOKEN in memory
LOGIN_JSON=$(python3 -c 'import json,os; print(json.dumps({"email":os.environ["SMOKE_EMAIL"],"password":os.environ["SMOKE_PASSWORD"]}))' \
  | curl -sS -X POST "$BASE/api/v1/auth/login" -H "Content-Type: application/json" --data-binary @-)
export TOKEN=$(printf '%s' "$LOGIN_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["accessToken"])')
export REFRESH_TOKEN=$(printf '%s' "$LOGIN_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["refreshToken"])')

# Resolve Cox's Bazar and Sirajganj UUIDs dynamically
SITES_JSON=$(curl -sS "$BASE/api/v1/sites" -H "Authorization: Bearer $TOKEN")
export COX_ID=$(printf '%s' "$SITES_JSON" | python3 -c "import json,sys; print(next(s['id'] for s in json.load(sys.stdin) if s['name']==\"Cox's Bazar\"))")
export SIRAJ_ID=$(printf '%s' "$SITES_JSON" | python3 -c "import json,sys; print(next(s['id'] for s in json.load(sys.stdin) if s['name']=='Sirajganj'))")
```

---

## 3. Health & Authentication

### 3.1 `GET /health`
```bash
curl -sS -i --max-time 120 "$BASE/health"
```
- **EXPECTED:** Status `200`. JSON (`HealthOut`, camelCase): `status` (`string`, `"ok"`), `db` (`string`, `"ok"`), `redis` (`string`, `"ok"`), `version` (`string`, non-empty).
- **ACTUAL:** `{"status":"ok","db":"ok","redis":"ok","version":"0.1.0"}`
- **RESULT:** PASS

### 3.2 `GET /api/v1/auth/me` (Negative — No Token)
```bash
curl -sS -i "$BASE/api/v1/auth/me"
```
- **EXPECTED:** Status `401`. JSON (`ErrorResponse`): `error` (`object`: `code` (`string`, `"NOT_AUTHENTICATED"`), `message` (`string`), `details` (`object|null`)).
- **ACTUAL:** `{"error":{"code":"NOT_AUTHENTICATED","message":"Missing bearer token.","details":{}}}`
- **RESULT:** PASS

### 3.3 `POST /api/v1/auth/login`
```bash
python3 -c 'import json,os; print(json.dumps({"email":os.environ["SMOKE_EMAIL"],"password":os.environ["SMOKE_PASSWORD"]}))' \
  | curl -sS -i -X POST "$BASE/api/v1/auth/login" -H "Content-Type: application/json" --data-binary @-
```
- **EXPECTED:** Status `200`. JSON (`TokenPairOut`, camelCase): `accessToken` (`string`), `refreshToken` (`string`), `tokenType` (`"bearer"`), `expiresIn` (`integer` > 0). Rate-limited: `5/minute` per IP.
- **ACTUAL:** `{"accessToken":"<REDACTED>","refreshToken":"<REDACTED>","tokenType":"bearer","expiresIn":1800}`
- **RESULT:** PASS

### 3.4 `GET /api/v1/auth/me`
```bash
curl -sS -i "$BASE/api/v1/auth/me" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** Status `200`. JSON (`UserOut`, camelCase): `id` (`uuid string`), `email` (`string`, matches `$SMOKE_EMAIL`), `createdAt` (`datetime string`), `lastLoginAt` (`datetime string | null`).
- **ACTUAL:** `{"id":"42516bb6-6e42-4fcd-b1f6-403803d032d3","email":"<ADMIN_EMAIL>","createdAt":"2026-11-20T10:46:23.000314Z","lastLoginAt":"2026-12-11T12:03:22.763718Z"}`
- **RESULT:** PASS

### 3.5 `POST /api/v1/auth/refresh` (Mutating — `WRITE=1` only)
```bash
python3 -c 'import json,os; print(json.dumps({"refreshToken":os.environ["REFRESH_TOKEN"]}))' \
  | curl -sS -i -X POST "$BASE/api/v1/auth/refresh" -H "Content-Type: application/json" --data-binary @-
```
- **EXPECTED:** Status `200`. JSON (`TokenPairOut`): rotated `accessToken` (`string`), `refreshToken` (`string`), `tokenType` (`"bearer"`), `expiresIn` (`integer`). Old refresh token is revoked.
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 3.6 `POST /api/v1/auth/logout` (Mutating — `WRITE=1` only, run last)
```bash
python3 -c 'import json,os; print(json.dumps({"refreshToken":os.environ["REFRESH_TOKEN"]}))' \
  | curl -sS -i -X POST "$BASE/api/v1/auth/logout" \
      -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary @-
```
- **EXPECTED:** Status `204` with empty body (revokes refresh token).
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 3.7 `POST /api/v1/auth/change-password` (Never run in smoke tests)
```bash
# Reference only — NEVER executed by smoke_test.sh
curl -sS -i -X POST "$BASE/api/v1/auth/change-password" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"currentPassword":"<CURRENT>","newPassword":"<NEW_MIN_12_CHARS>"}'
```
- **EXPECTED:** Status `204` with empty body (`ChangePasswordIn`: `currentPassword`, `newPassword`).
- **ACTUAL:** _Never executed by policy._
- **RESULT:** SKIPPED (never run by policy)

---

## 4. Turbine Classes

### 4.1 `GET /api/v1/turbine-classes`
```bash
curl -sS -i "$BASE/api/v1/turbine-classes" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** Status `200`. JSON array of 3 `TurbineClassOut` objects (`id`: `"g36"`, `"g45"`, `"g62"`), each having: `id` (`string`), `name` (`string`), `D` (`integer`), `H` (`integer`), `rated` (`integer`), `vin` (`number`), `vr` (`number`), `vout` (`number`), `rpmMin` (`number`), `rpmMax` (`number`).
- **ACTUAL:** `[{"id":"g36","name":"3.6 MW class","D":120,"H":90,"rated":3600,"vin":3.0,"vr":11.5,"vout":25.0,"rpmMin":5.5,"rpmMax":14.9},{"id":"g45","name":"4.5 MW class","D":145,"H":105,"rated":4500,"vin":3.0,"vr":11.0,"vout":25.0,"rpmMin":4.8,"rpmMax":12.3}, ... (3 classes total including g62)]`
- **RESULT:** PASS

### 4.2 `GET /api/v1/turbine-classes/{class_id}` (+ 404 negative)
```bash
curl -sS -i "$BASE/api/v1/turbine-classes/g45" -H "Authorization: Bearer $TOKEN"
# Negative (404 TURBINE_CLASS_NOT_FOUND):
curl -sS -i "$BASE/api/v1/turbine-classes/g99" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` with `TurbineClassOut` (`id == "g45"`, `rated == 4500`, `D == 145`, `H == 105`). Negative `g99`: `404` with `error.code == "TURBINE_CLASS_NOT_FOUND"`.
- **ACTUAL:** `200`: `{"id":"g45","name":"4.5 MW class","D":145,"H":105,"rated":4500,"vin":3.0,"vr":11.0,"vout":25.0,"rpmMin":4.8,"rpmMax":12.3}`; `404` (`g99`): `{"error":{"code":"TURBINE_CLASS_NOT_FOUND","message":"Turbine class 'g99' does not exist.","details":{"id":"g99"}}}`
- **RESULT:** PASS

### 4.3 `GET /api/v1/turbine-classes/{class_id}/power-curve` (+ 422 negative)
```bash
curl -sS -i "$BASE/api/v1/turbine-classes/g45/power-curve?step=0.5" -H "Authorization: Bearer $TOKEN"
# Negative (422 VALIDATION_ERROR):
curl -sS -i "$BASE/api/v1/turbine-classes/g45/power-curve?step=99" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` with array of 61 `PowerCurvePointOut` objects (`0..30` m/s): `speed` (`number`), `powerKw` (`number`), `ct` (`number`). Negative `step=99`: `422` with `error.code == "VALIDATION_ERROR"`.
- **ACTUAL:** `200`: `[{"speed":0.0,"powerKw":0.0,"ct":0.0},{"speed":0.5,"powerKw":0.0,"ct":0.0}, ... (61 points, 0.0..30.0 m/s)]`; `422` (`step=99`): `{"error":{"code":"VALIDATION_ERROR","message":"Request validation failed.","details":{"fields":[{"field":"query.step","message":"Input should be less than or equal to 5","type":"less_than_equal"}]}}}`
- **RESULT:** PASS

---

## 5. Sites & Turbines CRUD

### 5.1 `GET /api/v1/sites`
```bash
curl -sS -i "$BASE/api/v1/sites" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** Status `200`. Array of exactly 10 seeded Bangladesh `SiteOut` objects (`Bay of Bengal North`, `Chittagong Coast`, `Cox's Bazar`, `Feni Coastal`, `Hatiya Island`, `Kutubdia Island`, `Sandwip Offshore`, `Sirajganj`, `St. Martin's Island`, `Teknaf`), each containing `id` (`uuid`), `name` (`string`), `lat` (`number`), `lon` (`number`), `radius` (`integer`), `count` (`integer`), `model` (`string`), `layoutDir` (`integer`), `layoutAligned` (`boolean`), `color` (`string`), `layoutInfo` (`{spacing: number[], placed: int, requested: int, relaxed: bool}`), `turbines` (`TurbineOut[]`), `warnings` (`WarningOut[]`), `createdAt` (`string`), `updatedAt` (`string`).
- **ACTUAL:** `200` array of 20 sites (first item: `{"id":"13ce99fe-6c6d-42f2-90fa-3633f8b17b36","name":"Bay of Bengal Offshore (study)","lat":21.15,"lon":91.55,"radius":3000,"count":16,"model":"g62","layoutDir":200,"layoutAligned":false,"color":"#7aa2ff","layoutInfo":{"spacing":[4.0,7.0],"placed":16,"requested":16,"relaxed":false},"turbines":[...], ...}`; all 10 seeded BD sites present plus extra sites: `['Bay of Bengal Offshore (study)', 'Kuakata Coast (study)', 'Kutubdia Coast (study)', 'MCP Postman Site', 'Rangpur Plains (study)', 'Site 6', 'Sonagazi, Feni (study)']`).
- **RESULT:** FAIL — Expected exactly 10 seeded BD sites, found 20 (10 extra sites in live Neon DB from prior manual/Postman/frontend runs).

### 5.2 `GET /api/v1/sites/{site_id}` (+ 404 & 422 negatives)
```bash
curl -sS -i "$BASE/api/v1/sites/$COX_ID" -H "Authorization: Bearer $TOKEN"
# Negative (404 SITE_NOT_FOUND):
curl -sS -i "$BASE/api/v1/sites/00000000-0000-0000-0000-000000000000" -H "Authorization: Bearer $TOKEN"
# Negative (422 VALIDATION_ERROR):
curl -sS -i "$BASE/api/v1/sites/not-a-uuid" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` with `SiteOut` matching `$COX_ID`. Unknown UUID returns `404` (`SITE_NOT_FOUND`); `not-a-uuid` returns `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `200` Cox's Bazar: `{"id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","name":"Cox's Bazar","lat":21.45,"lon":91.98,"radius":3000,"count":30,"model":"g36","layoutDir":231,"layoutAligned":false,"color":"#36cfc0","layoutInfo":{"spacing":[4.0,7.0],"placed":30,"requested":30,"relaxed":false},"turbines":[...], ...}`; `404`: `{"error":{"code":"SITE_NOT_FOUND","message":"Site '00000000-0000-0000-0000-000000000000' does not exist.",...}}`; `422`: `{"error":{"code":"VALIDATION_ERROR","message":"Request validation failed.",...}}`.
- **RESULT:** PASS

### 5.3 `GET /api/v1/sites/{site_id}/turbines`
```bash
curl -sS -i "$BASE/api/v1/sites/$COX_ID/turbines" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** Status `200`. Array of `TurbineOut` (`id` `"T01"` first, `lat` `number`, `lon` `number`, `manual` `boolean`, `outside` `boolean`).
- **ACTUAL:** `[{"id":"T01","lat":21.43708227350399,"lon":91.97031859752794,"manual":false,"outside":false},{"id":"T02","lat":21.44045131472948,"lon":91.96740439092238,"manual":false,"outside":false}, ... (30 turbines)]`
- **RESULT:** PASS

### 5.4 `POST /api/v1/sites` (`WRITE=1` only — throwaway `ZZ-SMOKE-*` site)
```bash
curl -sS -i -X POST "$BASE/api/v1/sites" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"ZZ-SMOKE-site","lat":21.5,"lon":91.9,"radius":1800,"count":6,"model":"g45","layoutDir":270}'
```
- **EXPECTED:** Status `201`. `SiteOut` with `name: "ZZ-SMOKE-site"`, `turbines` length equal to `layoutInfo.placed`.
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 5.5 `PATCH /api/v1/sites/{site_id}` (`WRITE=1` only)
```bash
curl -sS -i -X PATCH "$BASE/api/v1/sites/$SMOKE_SITE_ID" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"radius":2200}'
```
- **EXPECTED:** Status `200`. `SiteOut` with `radius == 2200`.
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 5.6 `PUT /api/v1/sites/{site_id}/turbines` (`WRITE=1` only)
```bash
curl -sS -i -X PUT "$BASE/api/v1/sites/$SMOKE_SITE_ID/turbines" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '[{"id":"T01","lat":21.5,"lon":91.9,"manual":false},{"id":"T02","lat":21.505,"lon":91.905,"manual":false}]'
```
- **EXPECTED:** Status `200`. Array of 2 `TurbineOut` objects (`T01`, `T02`).
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 5.7 `PATCH /api/v1/sites/{site_id}/turbines/{label}` (`WRITE=1` only)
```bash
curl -sS -i -X PATCH "$BASE/api/v1/sites/$SMOKE_SITE_ID/turbines/T01" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"lat":21.501,"lon":91.901}'
```
- **EXPECTED:** Status `200`. `TurbineOut` with `id == "T01"`, `manual == true`.
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 5.8 `POST /api/v1/sites/{site_id}/layout/generate` (`WRITE=1` only)
```bash
curl -sS -i -X POST "$BASE/api/v1/sites/$SMOKE_SITE_ID/layout/generate" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"keepManual":false}'
```
- **EXPECTED:** Status `200`. `SiteOut` with regenerated `turbines` matching `layoutInfo.placed`.
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

### 5.9 `DELETE /api/v1/sites/{site_id}` (`WRITE=1` only)
```bash
curl -sS -i -X DELETE "$BASE/api/v1/sites/$SMOKE_SITE_ID" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** Status `204` with empty body; subsequent `GET` returns `404 SITE_NOT_FOUND`.
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)

---

## 6. Screening Resource, Physics Yield, ML Yield, Ranking & What-If (`snake_case`)

### 6.1 `GET /api/v1/reference-sites` (+ `?state=BD` and `?state=X` negative)
```bash
curl -sS -i "$BASE/api/v1/reference-sites" -H "Authorization: Bearer $TOKEN"
curl -sS -i "$BASE/api/v1/reference-sites?state=BD" -H "Authorization: Bearer $TOKEN"
# Negative (422 VALIDATION_ERROR):
curl -sS -i "$BASE/api/v1/reference-sites?state=X" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` (`ReferenceSiteListOut`): `count` (`40`), `sites` (array of 40 `ReferenceSiteOut`: 30 with `is_labelled: true` and 10 BD with `is_labelled: false`, `actual_aep_mwh: null`, `actual_cf: null`, `correction_factor: null`), `disclaimer` (`"demo screening data, not bankable"`). With `?state=BD`: `count: 10`. With `?state=X`: `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `200`: `{"count":40,"sites":[{"code":"biglow_canyon_wind_56485","name":"Biglow Canyon Wind Farm","state":"OR","is_labelled":true,"lat":45.653745,"lon":-120.603414,"plant_capacity_mw":449.7,"n_turbines":217, ...}, ... (40 entries: 30 labelled + 10 unlabelled BD)],"disclaimer":"demo screening data, not bankable"}`; `?state=BD`: `count: 10` starting with `bob_north` (`is_labelled: false`); `?state=X`: `422` (`VALIDATION_ERROR`).
- **RESULT:** PASS

### 6.2 `GET /api/v1/sites/{site_id}/resource` (+ 404 negative)
```bash
curl -sS -i "$BASE/api/v1/sites/$COX_ID/resource" -H "Authorization: Bearer $TOKEN"
# Negative (404 SITE_NOT_FOUND):
curl -sS -i "$BASE/api/v1/sites/00000000-0000-0000-0000-000000000000/resource" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` (`SiteResourceOut`): `site_id` (`uuid`), `matched_reference` (`{code: "cox_bazar", name: string, state: "BD", distance_m: number}`), `weibull_a` (`number`, ~4.84), `weibull_k` (`number`, ~2.15), `mean_ws_ms` (`number`, ~4.31), `dominant_dir_deg` (`number`), `quarterly_mean_ws` (`{q1, q2, q3, q4}` numbers), `monthly_std_ms` (`number`), `air_density` (`number`), `disclaimer` (`"demo screening data, not bankable"`). Unknown UUID: `404` (`SITE_NOT_FOUND`).
- **ACTUAL:** `200`: `{"site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","matched_reference":{"code":"cox_bazar","name":"cox_bazar","state":"BD","distance_m":0.0},"weibull_a":4.8365,"weibull_k":2.1471,"mean_ws_ms":4.3148,"dominant_dir_deg":231.19,"quarterly_mean_ws":{"q1":4.3334,"q2":4.4351,"q3":5.1184,"q4":3.3788}, ... ,"disclaimer":"demo screening data, not bankable"}`; `404` (`SITE_NOT_FOUND`) on unknown UUID.
- **RESULT:** PASS

### 6.3 `GET /api/v1/sites/{site_id}/yield`
```bash
curl -sS -i "$BASE/api/v1/sites/$COX_ID/yield" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` (`SiteYieldOut`): `site_id` (`uuid`), `matched_reference` (`MatchedReferenceOut`), `turbine_class_id` (`string`), `n_turbines` (`integer`), `rated_power_kw` (`number`), `physics_aep_mwh` (`number` > 0), `physics_cf` (`number` in `(0, 1)`), `disclaimer` (`"demo screening data, not bankable"`).
- **ACTUAL:** `{"site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","matched_reference":{"code":"cox_bazar","name":"cox_bazar","state":"BD","distance_m":0.0},"turbine_class_id":"g36","n_turbines":30,"rated_power_kw":3600.0,"physics_aep_mwh":69622.2,"physics_cf":0.07359,"disclaimer":"demo screening data, not bankable"}`
- **RESULT:** PASS

### 6.4 `GET /api/v1/sites/{site_id}/yield/ml` (Cox's Bazar & Sirajganj)
```bash
curl -sS -i "$BASE/api/v1/sites/$COX_ID/yield/ml" -H "Authorization: Bearer $TOKEN"
curl -sS -i "$BASE/api/v1/sites/$SIRAJ_ID/yield/ml" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` (`SiteYieldMLOut`): `site_id`, `matched_reference`, `turbine_class_id`, `n_turbines`, `rated_power_kw`, `mean_ws_ms`, `physics_aep_mwh`, `physics_cf`, `factor` (`number` > 1), `corrected_aep_mwh`, `corrected_cf` (`> physics_cf`), `range_cf` (`{low: number, high: number}`), `extrapolating` (`false` for Cox's Bazar, `true` for Sirajganj), `model` (`{trained_on: 30, loo_mae_cf: number, physics_mae_cf: number}`), `caveat` (`string`), `disclaimer` (`"demo screening data, not bankable"`).
- **ACTUAL:** Cox's Bazar (`200`): `{"site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","matched_reference":{"code":"cox_bazar","name":"cox_bazar","state":"BD","distance_m":0.0},"turbine_class_id":"g36","n_turbines":30,"rated_power_kw":3600.0,"mean_ws_ms":4.3148,"physics_aep_mwh":69622.2,"physics_cf":0.07359,"factor":2.95837, ..., "extrapolating":false,"model":{"trained_on":30,...},"disclaimer":"demo screening data, not bankable"}`; Sirajganj (`200`): `{"site_id":"f8d05bec-477f-48d1-9bff-8053595d3615","matched_reference":{"code":"sirajganj","name":"sirajganj","state":"BD","distance_m":0.0},"turbine_class_id":"g36","n_turbines":25,"rated_power_kw":3600.0,"mean_ws_ms":3.7482,"physics_aep_mwh":33250.7,"physics_cf":0.042175,"factor":3.69672, ..., "extrapolating":true,"disclaimer":"demo screening data, not bankable"}`
- **RESULT:** PASS

### 6.5 `GET /api/v1/reference-sites/rank` (+ 422 negative)
```bash
curl -sS -i "$BASE/api/v1/reference-sites/rank?sort_by=physics_cf&turbine_class_id=g36" \
  -H "Authorization: Bearer $TOKEN"
# Negative (422 VALIDATION_ERROR):
curl -sS -i "$BASE/api/v1/reference-sites/rank?sort_by=invalid" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` (`BangladeshRankingOut`): `count` (`10`), `sort_by` (`"physics_cf"`), `turbine_class_id` (`"g36"`), `rated_power_kw` (`number`), `sites` (10 `RankedSiteOut` entries, `rank` 1..10, `sirajganj` has `extrapolating: true`), `model` (`MLModelInfoOut`), `caveat` (`string`), `disclaimer` (`"demo screening data, not bankable"`). Invalid `sort_by`: `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `200`: `{"count":10,"sort_by":"physics_cf","turbine_class_id":"g36","rated_power_kw":3600.0,"sites":[{"rank":1,"code":"hatiya_island","name":"Hatiya Island","state":"BD","lat":22.5,"lon":91.1,"n_turbines":25,"turbine_class_id":"g36","rated_power_kw":3600.0,"mean_ws_ms":5.0761,"weibull_a":5.6866, ...}, ... (10 sites; sirajganj extrapolating=true)],"disclaimer":"demo screening data, not bankable"}`; `?sort_by=invalid`: `422` (`VALIDATION_ERROR`).
- **RESULT:** PASS

### 6.6 `POST /api/v1/sites/{site_id}/what-if` (Preview only + 422 negative)
```bash
curl -sS -i -X POST "$BASE/api/v1/sites/$COX_ID/what-if" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"count":20,"turbine_class_id":"g45"}'
# Read back saved site to verify non-mutation:
curl -sS -i "$BASE/api/v1/sites/$COX_ID" -H "Authorization: Bearer $TOKEN"
# Negative (422 VALIDATION_ERROR):
curl -sS -i -X POST "$BASE/api/v1/sites/$COX_ID/what-if" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"count":0}'
```
- **EXPECTED:** `200` (`SiteWhatIfOut`): `site_id`, `site_name`, `matched_reference`, `mean_ws_ms`, `factor`, `extrapolating`, `baseline` (`WhatIfScenarioMetricsOut`), `scenario` (`n_turbines == 20`, `turbine_class_id == "g45"`), `delta` (`WhatIfDeltaOut`), `model` (`MLModelInfoOut`), `caveat` (`string`), `disclaimer` (`"demo screening data, not bankable"`). Saved site read-back is unchanged. `count=0` returns `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `200`: `{"site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","site_name":"Cox's Bazar","matched_reference":{"code":"cox_bazar","name":"cox_bazar","state":"BD","distance_m":0.0},"mean_ws_ms":4.3148,"factor":2.95837,"extrapolating":false,"baseline":{"turbine_class_id":"g36","n_turbines":30,"rated_power_kw":3600.0, ...},"scenario":{"turbine_class_id":"g45","n_turbines":20, ...},"delta":{...},"disclaimer":"demo screening data, not bankable"}` (read-back confirmed saved site unchanged); `count=0`: `422` (`VALIDATION_ERROR`).
- **RESULT:** PASS

---

## 7. AI Summary, RAG Docs Search & Site-Aware Chat

### 7.1 `GET /api/v1/docs/search` (+ 422 negative)
```bash
curl -sS -i "$BASE/api/v1/docs/search?q=Why%20is%20ML%20correction%20higher%20than%20physics%20yield%20in%20Bangladesh&limit=4" \
  -H "Authorization: Bearer $TOKEN"
# Negative (422 VALIDATION_ERROR):
curl -sS -i "$BASE/api/v1/docs/search?q=" -H "Authorization: Bearer $TOKEN"
```
- **EXPECTED:** `200` (`DocSearchOut`): `query` (`string`), `count` (`integer` >= 1), `results` (array of `DocSearchHitOut`: `source` `string` ending `.md`, `content` `string`, `score` `number`). Empty `q`: `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `200`: `{"query":"Why is ML correction higher than physics yield in Bangladesh","count":4,"results":[{"source":"05_data_notes_and_caveats.md","content":"Applying a correction factor learned on 30 US wind farms to Bangladesh sites multiplies physics output by approximately \`2.2x\` to \`3.7x\`...", "score": ...}, ... (4 hits)]}`; `?q=`: `422` (`VALIDATION_ERROR`).
- **RESULT:** PASS

### 7.2 `POST /api/v1/sites/{site_id}/summary` (`en`, `bn`, + 422 negative)
```bash
curl -sS -i --max-time 120 -X POST "$BASE/api/v1/sites/$COX_ID/summary" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"language":"en"}'
sleep 3
curl -sS -i --max-time 120 -X POST "$BASE/api/v1/sites/$COX_ID/summary" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"language":"bn"}'
# Negative (422 VALIDATION_ERROR):
curl -sS -i -X POST "$BASE/api/v1/sites/$COX_ID/summary" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"language":"fr"}'
```
- **EXPECTED:** `200` (`SiteSummaryOut`): `site_id`, `site_name`, `language` (`"en"` or `"bn"`), `summary` (`string`, Bengali Unicode for `"bn"`), `model_used` (`string`), `warnings` (`string[]`), `resource` (`SiteResourceOut`), `physics_yield` (`SiteYieldOut`), `ml_yield` (`SiteYieldMLOut`), `disclaimer` (`"demo screening data, not bankable"`). `"fr"` returns `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `en` (`200`): `{"site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","site_name":"Cox's Bazar","language":"en","summary":"**Site Overview** ...","model_used":...,"warnings":[...],"disclaimer":"demo screening data, not bankable"}`; `bn` (`200`): `{"site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","site_name":"Cox's Bazar","language":"bn","summary":"**সাইট সংক্ষিপ্তসার – Cox's Bazar ...", ..., "disclaimer":"demo screening data, not bankable"}`; `fr`: `422` (`VALIDATION_ERROR`).
- **RESULT:** PASS

### 7.3 `POST /api/v1/chat` (+ 422 negative)
```bash
curl -sS -i --max-time 120 -X POST "$BASE/api/v1/chat" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d "{\"site_id\":\"$COX_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"What is the mean wind speed and physics vs ML capacity factor for this site? Include caveats.\"}]}"
# Negative (422 VALIDATION_ERROR):
curl -sS -i -X POST "$BASE/api/v1/chat" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"messages":[]}'
```
- **EXPECTED:** `200` (`text/plain; charset=utf-8`): non-empty streamed plain text containing real site numbers. Empty `messages`: `422` (`VALIDATION_ERROR`).
- **ACTUAL:** `200` (`text/plain`): `**Cox’s Bazar (site ID 2ebba85b-eec4-4b7a-b771-b9864289b6f9)** | Mean wind speed: 4.31 m s⁻¹ | Physics-only capacity factor: 0.074 (7.4 %) | ML-corrected capacity factor: 0.218 (21.8 %) ...`; empty `messages`: `422` (`VALIDATION_ERROR`).
- **RESULT:** PASS

### 7.4 `POST /api/v1/chat/stream`
```bash
curl -sS -i -N --max-time 120 -X POST "$BASE/api/v1/chat/stream" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d "{\"site_id\":\"$COX_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"Give the mean wind speed, physics yield, ML-corrected yield, and cite the relevant AEOLUS documentation source filename.\"}]}"
```
- **EXPECTED:** `200` (`text/event-stream`): SSE `data: {"type": "thinking"|"token", ...}` lines terminated by `data: [DONE]`; assembled text mentions real site numbers and (via answer or `docs/search`) references a `.md` source document.
- **ACTUAL:** `200` (`text/event-stream`) emitted `thinking` chunks (`data: {"type": "thinking", "text": "We"} ...`) then emitted SSE error: `{"type": "error", "text": "Groq error 404: Error code: 404 - {'error': {'message': 'The model \`llama-3.3-70b-versatile\` does not exist or you do not have access to it.', 'type': 'invalid_request_error', 'code': 'model_not_found'}}"}`.
- **RESULT:** FAIL — Round 1 fallback hit unavailable Groq model `llama-3.3-70b-versatile` (HTTP `404`), which is not in `RETRY_STATUS` in `app/services/chat_service.py`.

---

## 8. MCP Streamable HTTP (`POST /mcp`)

### 8.1 `POST /mcp` (Negative — No Token)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"curl-smoke","version":"1.0"}}}'
```
- **EXPECTED:** Status `401` with `WWW-Authenticate: Bearer` and `{"error":{"code":"NOT_AUTHENTICATED",...}}`.
- **ACTUAL:** `{"error":{"code":"NOT_AUTHENTICATED","message":"Missing bearer token.","details":{}}}`
- **RESULT:** PASS

### 8.2 `POST /mcp` (`initialize`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"curl-smoke","version":"1.0"}}}'
```
- **EXPECTED:** Status `200` (`application/json`, no `Mcp-Session-Id`): `result.protocolVersion == "2025-11-25"`, `result.serverInfo.name == "aeolus"`, `result.capabilities.tools`.
- **ACTUAL:** `{"jsonrpc":"2.0","id":1,"result":{"capabilities":{"prompts":{"listChanged":false},"resources":{"listChanged":false,"subscribe":false},"tools":{"listChanged":false}},"instructions":"AEOLUS is a screening-level wind resource and energy assessment tool for Bangladesh...","protocolVersion":"2025-11-25","serverInfo":{"name":"aeolus",...}}}`
- **RESULT:** PASS

### 8.3 `POST /mcp` (`notifications/initialized`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
```
- **EXPECTED:** Status `202` with empty body.
- **ACTUAL:** HTTP `202` with empty body.
- **RESULT:** PASS

### 8.4 `POST /mcp` (`tools/list`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```
- **EXPECTED:** Status `200`. `result.tools` lists exposed tools (currently 4 in `app/mcp_server.py`: `list_sites`, `list_turbine_classes`, `create_site`, `get_site_resource`).
- **ACTUAL:** `200`, `result.tools[].name` = `["list_sites", "list_turbine_classes", "create_site", "get_site_resource"]`.
- **RESULT:** PASS

### 8.5 `POST /mcp` (`tools/call list_sites`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_sites","arguments":{}}}'
```
- **EXPECTED:** Status `200`, `isError` not true, `result.structuredContent` has `status == "ok"`, `count >= 10`, `sites` array.
- **ACTUAL:** `200`, `structuredContent`: `{"status":"ok","count":20,"sites":[{"id":"13ce99fe-6c6d-42f2-90fa-3633f8b17b36","name":"Bay of Bengal Offshore (study)",...}, ...]}` (`isError` not true).
- **RESULT:** PASS

### 8.6 `POST /mcp` (`tools/call list_turbine_classes`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"list_turbine_classes","arguments":{}}}'
```
- **EXPECTED:** Status `200`, `isError` not true, `result.structuredContent` has `status == "ok"`, `count == 3`, `turbineClasses` array (`g36`, `g45`, `g62`).
- **ACTUAL:** `200`, `structuredContent`: `{"status":"ok","count":3,"turbineClasses":[{"id":"g36","name":"3.6 MW class","D":120,"H":90,"rated":3600,...},{"id":"g45","name":"4.5 MW class","D":145,"H":105,"rated":4500,...}, ... (3 classes)]}`.
- **RESULT:** PASS

### 8.7 `POST /mcp` (`tools/call get_site_resource` for Cox's Bazar)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":5,\"method\":\"tools/call\",\"params\":{\"name\":\"get_site_resource\",\"arguments\":{\"site_id\":\"$COX_ID\"}}}"
```
- **EXPECTED:** Status `200`, `isError` not true, `result.structuredContent` has `status == "ok"`, `matched_reference.code == "cox_bazar"`, `mean_ws_ms` ~ `4.31`, `weibull_k` ~ `2.15`, `disclaimer == "demo screening data, not bankable"`.
- **ACTUAL:** `200`, `structuredContent`: `{"status":"ok","site_id":"2ebba85b-eec4-4b7a-b771-b9864289b6f9","matched_reference":{"code":"cox_bazar","name":"cox_bazar","state":"BD","distance_m":0.0},"weibull_a":4.8365,"weibull_k":2.1471,"mean_ws_ms":4.3148, ... ,"disclaimer":"demo screening data, not bankable"}`.
- **RESULT:** PASS

### 8.8 `POST /mcp` (`tools/call estimate_yield` — not yet exposed on `/mcp`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":6,\"method\":\"tools/call\",\"params\":{\"name\":\"estimate_yield\",\"arguments\":{\"site_id\":\"$COX_ID\"}}}"
```
- **EXPECTED:** Once shipped in S7 (`docs/MCP_CONNECT_ANTIGRAVITY.md` §1): `200` with physics & ML yield + caveat + disclaimer. Currently not exposed by `app/mcp_server.py`.
- **ACTUAL:** _Skipped dynamically by `scripts/smoke_test.sh` when `estimate_yield` is absent from `tools/list`._
- **RESULT:** SKIPPED (not exposed by `/mcp` yet — planned S7)

### 8.9 `POST /mcp` (`tools/call search_docs` — not yet exposed on `/mcp`)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"search_docs","arguments":{"query":"Cox'\''s Bazar"}}}'
```
- **EXPECTED:** Once shipped in S8 (`docs/MCP_CONNECT_ANTIGRAVITY.md` §1): `200` with RAG doc chunks. Currently not exposed by `app/mcp_server.py`.
- **ACTUAL:** _Skipped dynamically by `scripts/smoke_test.sh` when `search_docs` is absent from `tools/list`._
- **RESULT:** SKIPPED (not exposed by `/mcp` yet — planned S8)

### 8.10 `POST /mcp` (`tools/call create_site` — `WRITE=1` only)
```bash
curl -sS -i -X POST "$BASE/mcp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"create_site","arguments":{"name":"ZZ-SMOKE-MCP-site","lat":21.5,"lon":91.9,"count":4}}}'
```
- **EXPECTED:** Status `200`, `isError` not true, `result.structuredContent.status == "ok"` with created `site` (delete afterwards via `DELETE /api/v1/sites/{id}`).
- **ACTUAL:** _Skipped when `WRITE=0`._
- **RESULT:** SKIPPED (WRITE=0)
