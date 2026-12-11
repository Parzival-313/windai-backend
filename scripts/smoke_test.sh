#!/usr/bin/env bash
# AEOLUS backend curl-based smoke test (Git Bash / bash + curl + python3).
# Reads BASE, SMOKE_EMAIL, SMOKE_PASSWORD, WRITE, VERBOSE from environment.
# Never reads .env, never stores credentials, and defaults to READ-ONLY (WRITE=0).

set -u

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

BASE="${BASE:-http://localhost:8000}"
BASE="${BASE%/}"
WRITE="${WRITE:-0}"
VERBOSE="${VERBOSE:-0}"
SMOKE_EMAIL="${SMOKE_EMAIL:-}"
SMOKE_PASSWORD="${SMOKE_PASSWORD:-}"

TMPDIR_SMOKE="$(mktemp -d)"
RESP_FILE="$TMPDIR_SMOKE/resp.txt"
PAYLOAD_FILE="$TMPDIR_SMOKE/payload.json"
CHECK_ERR=""

TOTAL=0
PASSED=0
FAILED=0
SKIPPED=0

TOKEN=""
REFRESH_TOKEN=""
COX_ID=""
SIRAJ_ID=""
SMOKE_SITE_ID=""
MCP_SMOKE_SITE_ID=""
DOCS_SEARCH_HAS_SOURCE=0
MCP_TOOLS_JSON="[]"

SUMMARY_LINES=()

cleanup() {
  if [ "$WRITE" = "1" ] && [ -n "$TOKEN" ]; then
    if [ -n "$SMOKE_SITE_ID" ]; then
      curl -sS --max-time 30 -X DELETE "$BASE/api/v1/sites/$SMOKE_SITE_ID" \
        -H "Authorization: Bearer $TOKEN" -o /dev/null || true
    fi
    if [ -n "$MCP_SMOKE_SITE_ID" ]; then
      curl -sS --max-time 30 -X DELETE "$BASE/api/v1/sites/$MCP_SMOKE_SITE_ID" \
        -H "Authorization: Bearer $TOKEN" -o /dev/null || true
    fi
  fi
  rm -rf "$TMPDIR_SMOKE"
}
trap cleanup EXIT

redact_preview() {
  local resp_path="$1"
  RESP_PATH="$resp_path" VERBOSE_FLAG="$VERBOSE" python3 - <<'PY'
import os, re, sys

path = os.environ["RESP_PATH"]
verbose = os.environ.get("VERBOSE_FLAG", "0") == "1"
pw = os.environ.get("SMOKE_PASSWORD", "")

try:
    raw = open(path, "r", encoding="utf-8", errors="replace").read()
except OSError as exc:
    print(f"<unreadable: {exc}>")
    sys.exit(0)

text = re.sub(r'("accessToken"\s*:\s*)"[^"]*"', r'\1"<REDACTED>"', raw)
text = re.sub(r'("refreshToken"\s*:\s*)"[^"]*"', r'\1"<REDACTED>"', text)
text = re.sub(r'eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}', '<REDACTED_JWT>', text)
if pw:
    text = text.replace(pw, "<REDACTED_PASSWORD>")

if verbose:
    print(text)
else:
    flat = text.replace("\r", " ").replace("\n", " ")
    if len(flat) > 300:
        print(flat[:300] + f"... [truncated, {len(flat)} chars]")
    else:
        print(flat)
PY
}

record_result() {
  local status="$1"
  local method="$2"
  local path="$3"
  local expected="$4"
  local actual="$5"
  local check_desc="$6"
  local detail="${7:-}"

  TOTAL=$((TOTAL + 1))
  case "$status" in
    PASS) PASSED=$((PASSED + 1)) ;;
    FAIL) FAILED=$((FAILED + 1)) ;;
    SKIPPED) SKIPPED=$((SKIPPED + 1)) ;;
  esac

  printf '[%s] %-6s %-48s | expected=%s actual=%s | %s\n' \
    "$status" "$method" "$path" "$expected" "$actual" "$check_desc"
  if [ -n "$detail" ]; then
    printf '       Detail: %s\n' "$detail"
  fi
  if [ "$status" != "SKIPPED" ]; then
    local preview
    preview="$(redact_preview "$RESP_FILE")"
    printf '       Body: %s\n' "$preview"
  fi
  SUMMARY_LINES+=("$(printf '%-7s | %-6s %-45s | %s' "$status" "$method" "$path" "$check_desc")")
}

http_call() {
  local method="$1"
  local url="$2"
  local timeout="${3:-60}"
  local auth_mode="${4:-bearer}"
  local body_file="${5:-}"
  local extra_header="${6:-}"

  : > "$RESP_FILE"
  local -a args=(
    -sS
    --connect-timeout 30
    --max-time "$timeout"
    -X "$method"
    -o "$RESP_FILE"
    -w '%{http_code}'
  )
  if [ "$auth_mode" = "bearer" ] && [ -n "$TOKEN" ]; then
    args+=(-H "Authorization: Bearer $TOKEN")
  fi
  if [ -n "$extra_header" ]; then
    args+=(-H "$extra_header")
  fi
  if [ -n "$body_file" ]; then
    args+=(-H "Content-Type: application/json" --data-binary "@$body_file")
  fi

  local code
  if ! code=$(curl "${args[@]}" "$url"); then
    echo "000"
    return 0
  fi
  echo "$code"
}

mcp_call() {
  local timeout="$1"
  local auth_mode="$2"
  local proto_header="$3"
  local body_file="$4"

  : > "$RESP_FILE"
  local -a args=(
    -sS
    --connect-timeout 30
    --max-time "$timeout"
    -X POST
    -H "Content-Type: application/json"
    -H "Accept: application/json, text/event-stream"
    -o "$RESP_FILE"
    -w '%{http_code}'
  )
  if [ "$auth_mode" = "bearer" ] && [ -n "$TOKEN" ]; then
    args+=(-H "Authorization: Bearer $TOKEN")
  fi
  if [ -n "$proto_header" ]; then
    args+=(-H "MCP-Protocol-Version: $proto_header")
  fi
  args+=(--data-binary "@$body_file")

  local code
  if ! code=$(curl "${args[@]}" "$BASE/mcp"); then
    echo "000"
    return 0
  fi
  echo "$code"
}

# Reads Python assertion body from stdin; sets CHECK_ERR on failure.
run_py_check() {
  local http_code="$1"
  local expected_code="$2"
  local script_tmp="$TMPDIR_SMOKE/check.py"
  cat > "$script_tmp"
  CHECK_ERR="$(
    HTTP_CODE="$http_code" \
    EXPECTED_CODE="$expected_code" \
    RESP_PATH="$RESP_FILE" \
    COX_ID="$COX_ID" \
    SIRAJ_ID="$SIRAJ_ID" \
    SMOKE_SITE_ID="$SMOKE_SITE_ID" \
    DOCS_HAS_SOURCE="$DOCS_SEARCH_HAS_SOURCE" \
    SCRIPT_PATH="$script_tmp" \
    python3 - <<'PY' 2>&1
import json, os, re, sys

http_code = os.environ["HTTP_CODE"]
expected_code = os.environ["EXPECTED_CODE"]
if http_code != expected_code:
    print(f"HTTP status mismatch: expected {expected_code}, got {http_code}")
    sys.exit(1)

raw = open(os.environ["RESP_PATH"], "r", encoding="utf-8", errors="replace").read()
code = open(os.environ["SCRIPT_PATH"], "r", encoding="utf-8").read()
ns = {"json": json, "os": os, "re": re, "sys": sys, "raw": raw}
exec(compile(code, os.environ["SCRIPT_PATH"], "exec"), ns)
PY
  )"
}

print_summary() {
  echo ""
  echo "================================================================================"
  echo "AEOLUS SMOKE TEST SUMMARY (BASE=$BASE, WRITE=$WRITE)"
  echo "================================================================================"
  printf 'Total: %d | Passed: %d | Failed: %d | Skipped: %d\n' \
    "$TOTAL" "$PASSED" "$FAILED" "$SKIPPED"
  echo "--------------------------------------------------------------------------------"
}

echo "================================================================================"
echo "AEOLUS Backend Smoke Test"
echo "BASE=$BASE  WRITE=$WRITE  VERBOSE=$VERBOSE"
echo "================================================================================"

# ------------------------------------------------------------------------------
# Phase A: Unauthenticated checks
# ------------------------------------------------------------------------------
code="$(http_call GET "$BASE/health" 120 none)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("status", "db", "redis", "version"):
    assert k in b, f"missing field: {k}"
assert b["status"] == "ok", f"status={b['status']} != ok"
assert b["db"] == "ok", f"db={b['db']} != ok"
assert b["redis"] == "ok", f"redis={b['redis']} != ok"
assert isinstance(b["version"], str) and b["version"], f"bad version={b['version']!r}"
PY
  record_result PASS GET "/health" "200" "$code" "status=ok, db=ok, redis=ok, version non-empty"
else
  record_result FAIL GET "/health" "200" "$code" "health check" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/auth/me" 60 none)"
if run_py_check "$code" "401" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "NOT_AUTHENTICATED", f"error.code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/auth/me (no token)" "401" "$code" "error.code=NOT_AUTHENTICATED"
else
  record_result FAIL GET "/api/v1/auth/me (no token)" "401" "$code" "unauthenticated guard" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"smoke-test","version":"1.0"}}}
JSON
code="$(mcp_call 60 none "" "$PAYLOAD_FILE")"
if run_py_check "$code" "401" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "NOT_AUTHENTICATED", f"error.code={b.get('error', {}).get('code')}"
PY
  record_result PASS POST "/mcp (no token)" "401" "$code" "error.code=NOT_AUTHENTICATED"
else
  record_result FAIL POST "/mcp (no token)" "401" "$code" "MCP auth guard" "$CHECK_ERR"
fi

# ------------------------------------------------------------------------------
# Credential gate
# ------------------------------------------------------------------------------
if [ -z "$SMOKE_EMAIL" ] || [ -z "$SMOKE_PASSWORD" ]; then
  echo ""
  echo "SMOKE_EMAIL or SMOKE_PASSWORD is not set in the environment."
  echo "Set them in Git Bash for one session without writing them to disk:"
  echo '  export SMOKE_EMAIL="your-admin-email@example.com"'
  echo '  read -rsp "SMOKE_PASSWORD: " SMOKE_PASSWORD; export SMOKE_PASSWORD; echo'
  echo '  bash scripts/smoke_test.sh'
  print_summary
  for line in "${SUMMARY_LINES[@]}"; do
    echo "  $line"
  done
  exit 2
fi

# ------------------------------------------------------------------------------
# Phase B: Login once + resolve seeded sites
# ------------------------------------------------------------------------------
python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({"email": os.environ["SMOKE_EMAIL"], "password": os.environ["SMOKE_PASSWORD"]}))
PY

code="$(http_call POST "$BASE/api/v1/auth/login" 60 none "$PAYLOAD_FILE")"
: > "$PAYLOAD_FILE"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("accessToken", "refreshToken", "tokenType", "expiresIn"):
    assert k in b, f"missing field: {k}"
assert isinstance(b["accessToken"], str) and b["accessToken"], "empty accessToken"
assert isinstance(b["refreshToken"], str) and b["refreshToken"], "empty refreshToken"
assert b["tokenType"] == "bearer", f"tokenType={b['tokenType']}"
assert isinstance(b["expiresIn"], int) and b["expiresIn"] > 0, f"expiresIn={b['expiresIn']}"
PY
  TOKEN="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; print(json.load(open(os.environ["RESP_PATH"], encoding="utf-8"))["accessToken"])')"
  REFRESH_TOKEN="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; print(json.load(open(os.environ["RESP_PATH"], encoding="utf-8"))["refreshToken"])')"
  record_result PASS POST "/api/v1/auth/login" "200" "$code" "accessToken, refreshToken, tokenType=bearer"
else
  record_result FAIL POST "/api/v1/auth/login" "200" "$code" "login failed" "$CHECK_ERR"
  print_summary
  exit 1
fi

code="$(http_call GET "$BASE/api/v1/auth/me" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("id", "email", "createdAt", "lastLoginAt"):
    assert k in b, f"missing field: {k}"
assert b["email"].lower() == os.environ["SMOKE_EMAIL"].lower(), f"email={b['email']}"
PY
  record_result PASS GET "/api/v1/auth/me" "200" "$code" "id, email, createdAt, lastLoginAt"
else
  record_result FAIL GET "/api/v1/auth/me" "200" "$code" "current user fields" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert isinstance(b, list), "expected JSON array"
expected_bd = {
    "Bay of Bengal North", "Chittagong Coast", "Cox's Bazar", "Feni Coastal",
    "Hatiya Island", "Kutubdia Island", "Sandwip Offshore", "Sirajganj",
    "St. Martin's Island", "Teknaf",
}
req_keys = ("id","name","lat","lon","radius","count","model","layoutDir","layoutAligned","color","layoutInfo","turbines","warnings","createdAt","updatedAt")
for s in b:
    for k in req_keys:
        assert k in s, f"site missing field: {k}"
names = [s["name"] for s in b]
missing = sorted(expected_bd - set(names))
extra = sorted(set(names) - expected_bd)
assert not missing, f"missing seeded BD sites: {missing}"
assert len(b) == 10 and not extra, f"expected exactly 10 seeded BD sites, found {len(b)}; extra={extra}"
PY
  record_result PASS GET "/api/v1/sites" "200" "$code" "exactly 10 seeded BD sites, SiteOut keys"
else
  record_result FAIL GET "/api/v1/sites" "200" "$code" "10 seeded BD sites check" "$CHECK_ERR"
fi

COX_ID="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; sites=json.load(open(os.environ["RESP_PATH"], encoding="utf-8")); print(next((s["id"] for s in sites if s["name"]=="Cox\x27s Bazar"), ""))')"
SIRAJ_ID="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; sites=json.load(open(os.environ["RESP_PATH"], encoding="utf-8")); print(next((s["id"] for s in sites if s["name"]=="Sirajganj"), ""))')"

if [ -z "$COX_ID" ] || [ -z "$SIRAJ_ID" ]; then
  echo "FATAL: Could not resolve Cox's Bazar ($COX_ID) or Sirajganj ($SIRAJ_ID) from GET /api/v1/sites."
  print_summary
  exit 1
fi

# ------------------------------------------------------------------------------
# Phase C: Read-only REST endpoints + negative cases
# ------------------------------------------------------------------------------
code="$(http_call GET "$BASE/api/v1/turbine-classes" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert [c["id"] for c in b] == ["g36", "g45", "g62"], f"ids={[c.get('id') for c in b]}"
for c in b:
    for k in ("id","name","D","H","rated","vin","vr","vout","rpmMin","rpmMax"):
        assert k in c, f"missing field {k}"
PY
  record_result PASS GET "/api/v1/turbine-classes" "200" "$code" "g36, g45, g62 with camelCase/alias keys"
else
  record_result FAIL GET "/api/v1/turbine-classes" "200" "$code" "turbine classes" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/turbine-classes/g45" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("id","name","D","H","rated","vin","vr","vout","rpmMin","rpmMax"):
    assert k in b, f"missing field {k}"
assert b["id"] == "g45" and b["rated"] == 4500, f"got id={b['id']}, rated={b['rated']}"
PY
  record_result PASS GET "/api/v1/turbine-classes/{class_id}" "200" "$code" "id=g45, rated=4500"
else
  record_result FAIL GET "/api/v1/turbine-classes/{class_id}" "200" "$code" "single turbine class" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/turbine-classes/g99" 60 bearer)"
if run_py_check "$code" "404" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "TURBINE_CLASS_NOT_FOUND", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/turbine-classes/g99 (unknown)" "404" "$code" "error.code=TURBINE_CLASS_NOT_FOUND"
else
  record_result FAIL GET "/api/v1/turbine-classes/g99 (unknown)" "404" "$code" "unknown turbine class" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/turbine-classes/g45/power-curve?step=0.5" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert len(b) == 61, f"len={len(b)} != 61"
assert b[0]["speed"] == 0 and b[-1]["speed"] == 30, f"bounds {b[0]['speed']}..{b[-1]['speed']}"
for p in b:
    for k in ("speed","powerKw","ct"):
        assert k in p, f"missing {k}"
PY
  record_result PASS GET "/api/v1/turbine-classes/{class_id}/power-curve" "200" "$code" "61 points 0..30 m/s, speed/powerKw/ct"
else
  record_result FAIL GET "/api/v1/turbine-classes/{class_id}/power-curve" "200" "$code" "power curve" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/turbine-classes/g45/power-curve?step=99" 60 bearer)"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/turbine-classes/g45/power-curve?step=99" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL GET "/api/v1/turbine-classes/g45/power-curve?step=99" "422" "$code" "bad step validation" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/$COX_ID" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("id","name","lat","lon","radius","count","model","layoutDir","layoutAligned","color","layoutInfo","turbines","warnings","createdAt","updatedAt"):
    assert k in b, f"missing {k}"
assert b["id"] == os.environ["COX_ID"], "id mismatch"
PY
  record_result PASS GET "/api/v1/sites/{site_id}" "200" "$code" "Cox's Bazar SiteOut keys"
else
  record_result FAIL GET "/api/v1/sites/{site_id}" "200" "$code" "get site" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/00000000-0000-0000-0000-000000000000" 60 bearer)"
if run_py_check "$code" "404" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "SITE_NOT_FOUND", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/sites/{unknown_uuid}" "404" "$code" "error.code=SITE_NOT_FOUND"
else
  record_result FAIL GET "/api/v1/sites/{unknown_uuid}" "404" "$code" "unknown site 404" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/not-a-uuid" 60 bearer)"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/sites/not-a-uuid" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL GET "/api/v1/sites/not-a-uuid" "422" "$code" "invalid uuid 422" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/$COX_ID/turbines" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert isinstance(b, list) and len(b) > 0, "empty turbines list"
assert b[0]["id"] == "T01", f"first id={b[0].get('id')}"
for t in b:
    for k in ("id","lat","lon","manual","outside"):
        assert k in t, f"missing {k}"
PY
  record_result PASS GET "/api/v1/sites/{site_id}/turbines" "200" "$code" "T01 first, TurbineOut keys"
else
  record_result FAIL GET "/api/v1/sites/{site_id}/turbines" "200" "$code" "list turbines" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/reference-sites" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b.get("count") == 40 and len(b.get("sites", [])) == 40, f"count={b.get('count')}, len={len(b.get('sites', []))}"
labelled = sum(1 for s in b["sites"] if s.get("is_labelled"))
assert labelled == 30, f"labelled={labelled} != 30"
assert b.get("disclaimer") == "demo screening data, not bankable", f"disclaimer={b.get('disclaimer')!r}"
PY
  record_result PASS GET "/api/v1/reference-sites" "200" "$code" "40 entries (30 labelled), disclaimer"
else
  record_result FAIL GET "/api/v1/reference-sites" "200" "$code" "reference sites" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/reference-sites?state=BD" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b.get("count") == 10 and len(b.get("sites", [])) == 10, f"count={b.get('count')}"
assert all(s["state"] == "BD" and s["is_labelled"] is False and s["actual_aep_mwh"] is None for s in b["sites"]), "BD unlabelled check failed"
assert b.get("disclaimer") == "demo screening data, not bankable"
PY
  record_result PASS GET "/api/v1/reference-sites?state=BD" "200" "$code" "10 unlabelled BD entries, disclaimer"
else
  record_result FAIL GET "/api/v1/reference-sites?state=BD" "200" "$code" "reference sites BD filter" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/reference-sites?state=X" 60 bearer)"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/reference-sites?state=X" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL GET "/api/v1/reference-sites?state=X" "422" "$code" "invalid state filter" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/$COX_ID/resource" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("site_id","matched_reference","weibull_a","weibull_k","mean_ws_ms","dominant_dir_deg","quarterly_mean_ws","monthly_std_ms","air_density","disclaimer"):
    assert k in b, f"missing {k}"
assert b["matched_reference"]["code"] == "cox_bazar", f"ref={b['matched_reference']}"
assert abs(b["mean_ws_ms"] - 4.31) <= 0.05, f"mean_ws_ms={b['mean_ws_ms']} not ~4.31"
assert abs(b["weibull_k"] - 2.15) <= 0.05, f"weibull_k={b['weibull_k']} not ~2.15"
assert b["disclaimer"] == "demo screening data, not bankable", f"disclaimer={b['disclaimer']!r}"
PY
  record_result PASS GET "/api/v1/sites/{site_id}/resource (Cox's Bazar)" "200" "$code" "mean_ws_ms~4.31, weibull_k~2.15, disclaimer"
else
  record_result FAIL GET "/api/v1/sites/{site_id}/resource (Cox's Bazar)" "200" "$code" "Cox's Bazar resource" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/00000000-0000-0000-0000-000000000000/resource" 60 bearer)"
if run_py_check "$code" "404" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "SITE_NOT_FOUND", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/sites/{unknown_uuid}/resource" "404" "$code" "error.code=SITE_NOT_FOUND"
else
  record_result FAIL GET "/api/v1/sites/{unknown_uuid}/resource" "404" "$code" "unknown site resource" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/$COX_ID/yield" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("site_id","matched_reference","turbine_class_id","n_turbines","rated_power_kw","physics_aep_mwh","physics_cf","disclaimer"):
    assert k in b, f"missing {k}"
assert b["physics_aep_mwh"] > 0, f"physics_aep_mwh={b['physics_aep_mwh']}"
assert 0 < b["physics_cf"] < 1, f"physics_cf={b['physics_cf']}"
assert b["disclaimer"] == "demo screening data, not bankable", f"disclaimer={b['disclaimer']!r}"
PY
  record_result PASS GET "/api/v1/sites/{site_id}/yield (Cox's Bazar)" "200" "$code" "physics_aep_mwh>0, 0<physics_cf<1, disclaimer"
else
  record_result FAIL GET "/api/v1/sites/{site_id}/yield (Cox's Bazar)" "200" "$code" "Cox's Bazar yield" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/$COX_ID/yield/ml" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("site_id","matched_reference","turbine_class_id","n_turbines","rated_power_kw","mean_ws_ms","physics_aep_mwh","physics_cf","factor","corrected_aep_mwh","corrected_cf","range_cf","extrapolating","model","caveat","disclaimer"):
    assert k in b, f"missing {k}"
assert b["corrected_cf"] > b["physics_cf"], f"corrected_cf={b['corrected_cf']} <= physics_cf={b['physics_cf']}"
assert b["extrapolating"] is False, f"expected extrapolating=False, got {b['extrapolating']}"
assert b["model"]["trained_on"] == 30, f"trained_on={b['model']['trained_on']}"
assert b["disclaimer"] == "demo screening data, not bankable"
PY
  record_result PASS GET "/api/v1/sites/{site_id}/yield/ml (Cox's Bazar)" "200" "$code" "corrected_cf > physics_cf, extrapolating=false, disclaimer"
else
  record_result FAIL GET "/api/v1/sites/{site_id}/yield/ml (Cox's Bazar)" "200" "$code" "Cox's Bazar ML yield" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/sites/$SIRAJ_ID/yield/ml" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b["corrected_cf"] > b["physics_cf"], "corrected_cf <= physics_cf"
assert b["extrapolating"] is True, f"expected extrapolating=True for Sirajganj, got {b['extrapolating']}"
assert b["disclaimer"] == "demo screening data, not bankable"
PY
  record_result PASS GET "/api/v1/sites/{site_id}/yield/ml (Sirajganj)" "200" "$code" "extrapolating=true, disclaimer"
else
  record_result FAIL GET "/api/v1/sites/{site_id}/yield/ml (Sirajganj)" "200" "$code" "Sirajganj ML yield" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/reference-sites/rank?sort_by=physics_cf&turbine_class_id=g36" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("count","sort_by","turbine_class_id","rated_power_kw","sites","model","caveat","disclaimer"):
    assert k in b, f"missing {k}"
assert b["count"] == 10 and len(b["sites"]) == 10, f"count={b['count']}"
siraj = next((s for s in b["sites"] if s["code"] == "sirajganj"), None)
assert siraj is not None and siraj["extrapolating"] is True, "sirajganj extrapolating!=True"
assert b["disclaimer"] == "demo screening data, not bankable"
PY
  record_result PASS GET "/api/v1/reference-sites/rank" "200" "$code" "10 BD sites, sirajganj extrapolating=true, disclaimer"
else
  record_result FAIL GET "/api/v1/reference-sites/rank" "200" "$code" "ranking" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/reference-sites/rank?sort_by=invalid" 60 bearer)"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/reference-sites/rank?sort_by=invalid" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL GET "/api/v1/reference-sites/rank?sort_by=invalid" "422" "$code" "invalid sort_by" "$CHECK_ERR"
fi

BEFORE_SNAPSHOT="$TMPDIR_SMOKE/site_before.json"
BEFORE_CODE="$(http_call GET "$BASE/api/v1/sites/$COX_ID" 60 bearer)"
cp "$RESP_FILE" "$BEFORE_SNAPSHOT"

cat > "$PAYLOAD_FILE" <<'JSON'
{"count": 20, "turbine_class_id": "g45"}
JSON
code="$(http_call POST "$BASE/api/v1/sites/$COX_ID/what-if" 60 bearer "$PAYLOAD_FILE")"
WHATIF_RESP="$TMPDIR_SMOKE/whatif.json"
cp "$RESP_FILE" "$WHATIF_RESP"

AFTER_CODE="$(http_call GET "$BASE/api/v1/sites/$COX_ID" 60 bearer)"
AFTER_SNAPSHOT="$TMPDIR_SMOKE/site_after.json"
cp "$RESP_FILE" "$AFTER_SNAPSHOT"
cp "$WHATIF_RESP" "$RESP_FILE"

if BEFORE_PATH="$BEFORE_SNAPSHOT" AFTER_PATH="$AFTER_SNAPSHOT" BEFORE_CODE="$BEFORE_CODE" AFTER_CODE="$AFTER_CODE" \
  run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("site_id","site_name","matched_reference","mean_ws_ms","factor","extrapolating","baseline","scenario","delta","model","caveat","disclaimer"):
    assert k in b, f"missing {k}"
assert b["scenario"]["n_turbines"] == 20 and b["scenario"]["turbine_class_id"] == "g45", "scenario mismatch"
assert b["disclaimer"] == "demo screening data, not bankable"
assert os.environ["BEFORE_CODE"] == "200" and os.environ["AFTER_CODE"] == "200"
before = json.load(open(os.environ["BEFORE_PATH"], encoding="utf-8"))
after = json.load(open(os.environ["AFTER_PATH"], encoding="utf-8"))
for f in ("count", "model", "radius", "layoutDir", "updatedAt"):
    assert before[f] == after[f], f"site mutated! {f}: {before[f]} -> {after[f]}"
assert len(before["turbines"]) == len(after["turbines"]), "turbine count mutated!"
PY
  record_result PASS POST "/api/v1/sites/{site_id}/what-if" "200" "$code" "preview metrics + disclaimer + site unchanged on read-back"
else
  record_result FAIL POST "/api/v1/sites/{site_id}/what-if" "200" "$code" "what-if preview & non-mutation" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"count": 0}
JSON
code="$(http_call POST "$BASE/api/v1/sites/$COX_ID/what-if" 60 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS POST "/api/v1/sites/{site_id}/what-if (count=0)" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL POST "/api/v1/sites/{site_id}/what-if (count=0)" "422" "$code" "what-if validation" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/docs/search?q=Why+is+ML+correction+higher+than+physics+yield+in+Bangladesh&limit=4" 60 bearer)"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("query","count","results"):
    assert k in b, f"missing {k}"
assert b["count"] >= 1 and len(b["results"]) >= 1, f"empty results: count={b['count']}"
for hit in b["results"]:
    for k in ("source","content","score"):
        assert k in hit, f"hit missing {k}"
    assert isinstance(hit["source"], str) and hit["source"], "empty source"
    assert isinstance(hit["content"], str) and hit["content"], "empty content"
    assert isinstance(hit["score"], (int, float)), "non-numeric score"
PY
  DOCS_SEARCH_HAS_SOURCE=1
  record_result PASS GET "/api/v1/docs/search" "200" "$code" "results with source, content, score"
else
  record_result FAIL GET "/api/v1/docs/search" "200" "$code" "docs search" "$CHECK_ERR"
fi

code="$(http_call GET "$BASE/api/v1/docs/search?q=" 60 bearer)"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS GET "/api/v1/docs/search?q= (empty)" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL GET "/api/v1/docs/search?q= (empty)" "422" "$code" "docs search validation" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"language": "en"}
JSON
code="$(http_call POST "$BASE/api/v1/sites/$COX_ID/summary" 120 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("site_id","site_name","language","summary","model_used","warnings","resource","physics_yield","ml_yield","disclaimer"):
    assert k in b, f"missing {k}"
assert b["language"] == "en"
assert isinstance(b["summary"], str) and b["summary"].strip(), "empty summary"
assert isinstance(b["model_used"], str) and b["model_used"].strip(), "empty model_used"
assert isinstance(b["warnings"], list) and len(b["warnings"]) > 0, "empty warnings"
assert b["disclaimer"] == "demo screening data, not bankable"
PY
  record_result PASS POST "/api/v1/sites/{site_id}/summary (en)" "200" "$code" "English summary, model_used, warnings, disclaimer"
else
  record_result FAIL POST "/api/v1/sites/{site_id}/summary (en)" "200" "$code" "summary en" "$CHECK_ERR"
fi

sleep 3
cat > "$PAYLOAD_FILE" <<'JSON'
{"language": "bn"}
JSON
code="$(http_call POST "$BASE/api/v1/sites/$COX_ID/summary" 120 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
for k in ("site_id","site_name","language","summary","model_used","warnings","resource","physics_yield","ml_yield","disclaimer"):
    assert k in b, f"missing {k}"
assert b["language"] == "bn"
assert isinstance(b["summary"], str) and b["summary"].strip(), "empty summary"
assert re.search(r"[\u0980-\u09FF]", b["summary"]), "summary contains no Bengali script characters"
assert b["disclaimer"] == "demo screening data, not bankable"
PY
  record_result PASS POST "/api/v1/sites/{site_id}/summary (bn)" "200" "$code" "Bangla summary (Bengali script), disclaimer"
else
  record_result FAIL POST "/api/v1/sites/{site_id}/summary (bn)" "200" "$code" "summary bn" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"language": "fr"}
JSON
code="$(http_call POST "$BASE/api/v1/sites/$COX_ID/summary" 60 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS POST "/api/v1/sites/{site_id}/summary (invalid lang)" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL POST "/api/v1/sites/{site_id}/summary (invalid lang)" "422" "$code" "summary validation" "$CHECK_ERR"
fi

sleep 3
COX_ID="$COX_ID" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({
    "site_id": os.environ["COX_ID"],
    "messages": [{"role": "user", "content": "What is the mean wind speed and physics vs ML capacity factor for this site? Include caveats."}],
}))
PY
code="$(http_call POST "$BASE/api/v1/chat" 120 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
assert raw.strip(), "empty chat response"
assert re.search(r"\d+(?:\.\d+)?", raw), "chat reply contained no numbers"
PY
  record_result PASS POST "/api/v1/chat (site_id)" "200" "$code" "non-empty text reply with numbers"
else
  record_result FAIL POST "/api/v1/chat (site_id)" "200" "$code" "site-aware plain chat" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"messages": []}
JSON
code="$(http_call POST "$BASE/api/v1/chat" 60 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "422" <<'PY'; then
b = json.loads(raw)
assert b["error"]["code"] == "VALIDATION_ERROR", f"code={b.get('error', {}).get('code')}"
PY
  record_result PASS POST "/api/v1/chat (empty messages)" "422" "$code" "error.code=VALIDATION_ERROR"
else
  record_result FAIL POST "/api/v1/chat (empty messages)" "422" "$code" "chat validation" "$CHECK_ERR"
fi

sleep 3
COX_ID="$COX_ID" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({
    "site_id": os.environ["COX_ID"],
    "messages": [{"role": "user", "content": "Give the mean wind speed, physics yield, ML-corrected yield, and cite the relevant AEOLUS documentation source filename."}],
}))
PY
code="$(http_call POST "$BASE/api/v1/chat/stream" 120 bearer "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
assert "data: [DONE]" in raw, "missing data: [DONE] SSE terminator"
tokens = []
for line in raw.splitlines():
    if not line.startswith("data: "):
        continue
    payload = line[6:].strip()
    if payload == "[DONE]":
        continue
    ev = json.loads(payload)
    if ev.get("type") == "error":
        raise AssertionError(f"SSE error event: {ev}")
    if ev.get("type") == "token":
        tokens.append(ev.get("text", ""))
full_text = "".join(tokens)
assert full_text.strip(), "no token text emitted in SSE stream"
assert re.search(r"\d+(?:\.\d+)?", full_text), "streamed reply contained no numbers"
has_source_in_reply = bool(re.search(r"\b\d{2}_[a-z0-9_]+\.md\b", full_text))
assert has_source_in_reply or os.environ.get("DOCS_HAS_SOURCE") == "1", "neither chat stream nor docs/search showed a source document"
PY
  record_result PASS POST "/api/v1/chat/stream (site_id)" "200" "$code" "SSE tokens + [DONE] + real numbers + source doc"
else
  record_result FAIL POST "/api/v1/chat/stream (site_id)" "200" "$code" "site-aware SSE stream" "$CHECK_ERR"
fi

# ------------------------------------------------------------------------------
# Phase D: MCP Streamable HTTP (/mcp)
# ------------------------------------------------------------------------------
cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"aeolus-smoke-test","version":"1.0"}}}
JSON
code="$(mcp_call 60 bearer "" "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res["protocolVersion"] == "2025-11-25", f"protocolVersion={res.get('protocolVersion')}"
assert res["serverInfo"]["name"] == "aeolus", f"serverInfo={res.get('serverInfo')}"
PY
  record_result PASS POST "/mcp (initialize)" "200" "$code" "protocolVersion=2025-11-25, serverInfo.name=aeolus"
else
  record_result FAIL POST "/mcp (initialize)" "200" "$code" "MCP initialize" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","method":"notifications/initialized"}
JSON
code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
if run_py_check "$code" "202" <<'PY'; then
assert raw == "", f"expected empty body on 202, got {raw!r}"
PY
  record_result PASS POST "/mcp (notifications/initialized)" "202" "$code" "empty body"
else
  record_result FAIL POST "/mcp (notifications/initialized)" "202" "$code" "MCP initialized notification" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
JSON
code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
tools = [t["name"] for t in b["result"]["tools"]]
assert len(tools) >= 1, "empty tool list"
PY
  MCP_TOOLS_JSON="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; b=json.load(open(os.environ["RESP_PATH"], encoding="utf-8")); print(json.dumps([t["name"] for t in b["result"]["tools"]]))')"
  echo "       MCP tools exposed: $MCP_TOOLS_JSON"
  record_result PASS POST "/mcp (tools/list)" "200" "$code" "tools=$MCP_TOOLS_JSON"
else
  record_result FAIL POST "/mcp (tools/list)" "200" "$code" "MCP tools/list" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_sites","arguments":{}}}
JSON
code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res.get("isError") is not True, f"tool error: {res}"
sc = res["structuredContent"]
assert sc["status"] == "ok" and sc["count"] >= 10, f"status={sc.get('status')}, count={sc.get('count')}"
PY
  record_result PASS POST "/mcp (tools/call list_sites)" "200" "$code" "status=ok, count>=10, no error"
else
  record_result FAIL POST "/mcp (tools/call list_sites)" "200" "$code" "MCP list_sites" "$CHECK_ERR"
fi

cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"list_turbine_classes","arguments":{}}}
JSON
code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res.get("isError") is not True, f"tool error: {res}"
sc = res["structuredContent"]
assert sc["status"] == "ok" and sc["count"] == 3, f"count={sc.get('count')}"
PY
  record_result PASS POST "/mcp (tools/call list_turbine_classes)" "200" "$code" "status=ok, count=3, no error"
else
  record_result FAIL POST "/mcp (tools/call list_turbine_classes)" "200" "$code" "MCP list_turbine_classes" "$CHECK_ERR"
fi

COX_ID="$COX_ID" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({
    "jsonrpc": "2.0",
    "id": 5,
    "method": "tools/call",
    "params": {"name": "get_site_resource", "arguments": {"site_id": os.environ["COX_ID"]}},
}))
PY
code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res.get("isError") is not True, f"tool error: {res}"
sc = res["structuredContent"]
assert sc["status"] == "ok"
assert abs(sc["mean_ws_ms"] - 4.31) <= 0.05
assert abs(sc["weibull_k"] - 2.15) <= 0.05
assert sc["disclaimer"] == "demo screening data, not bankable"
PY
  record_result PASS POST "/mcp (tools/call get_site_resource)" "200" "$code" "status=ok, mean_ws_ms~4.31, weibull_k~2.15, no error"
else
  record_result FAIL POST "/mcp (tools/call get_site_resource)" "200" "$code" "MCP get_site_resource" "$CHECK_ERR"
fi

if MCP_TOOLS_JSON="$MCP_TOOLS_JSON" python3 -c 'import json,os,sys; sys.exit(0 if "estimate_yield" in json.loads(os.environ["MCP_TOOLS_JSON"]) else 1)'; then
  COX_ID="$COX_ID" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({
    "jsonrpc": "2.0",
    "id": 6,
    "method": "tools/call",
    "params": {"name": "estimate_yield", "arguments": {"site_id": os.environ["COX_ID"]}},
}))
PY
  code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
  if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res.get("isError") is not True, f"tool error: {res}"
assert res.get("structuredContent") or res.get("content"), "empty result"
PY
    record_result PASS POST "/mcp (tools/call estimate_yield)" "200" "$code" "non-empty, no error"
  else
    record_result FAIL POST "/mcp (tools/call estimate_yield)" "200" "$code" "MCP estimate_yield" "$CHECK_ERR"
  fi
else
  record_result SKIPPED POST "/mcp (tools/call estimate_yield)" "200" "-" "not exposed by /mcp yet (planned S7 per docs/MCP_CONNECT_ANTIGRAVITY.md)"
fi

if MCP_TOOLS_JSON="$MCP_TOOLS_JSON" python3 -c 'import json,os,sys; sys.exit(0 if "search_docs" in json.loads(os.environ["MCP_TOOLS_JSON"]) else 1)'; then
  cat > "$PAYLOAD_FILE" <<'JSON'
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"search_docs","arguments":{"query":"Cox's Bazar"}}}
JSON
  code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
  if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res.get("isError") is not True, f"tool error: {res}"
assert res.get("structuredContent") or res.get("content"), "empty result"
PY
    record_result PASS POST "/mcp (tools/call search_docs)" "200" "$code" "non-empty, no error"
  else
    record_result FAIL POST "/mcp (tools/call search_docs)" "200" "$code" "MCP search_docs" "$CHECK_ERR"
  fi
else
  record_result SKIPPED POST "/mcp (tools/call search_docs)" "200" "-" "not exposed by /mcp yet (planned S8 per docs/MCP_CONNECT_ANTIGRAVITY.md)"
fi

if [ "$WRITE" = "1" ]; then
  ts="$(date +%s)"
  TS_VAL="$ts" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({
    "jsonrpc": "2.0",
    "id": 8,
    "method": "tools/call",
    "params": {
        "name": "create_site",
        "arguments": {"name": f"ZZ-SMOKE-MCP-{os.environ['TS_VAL']}", "lat": 21.5, "lon": 91.9, "count": 4},
    },
}))
PY
  code="$(mcp_call 60 bearer "2025-11-25" "$PAYLOAD_FILE")"
  if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert "error" not in b, f"JSON-RPC error: {b.get('error')}"
res = b["result"]
assert res.get("isError") is not True, f"tool error: {res}"
sc = res["structuredContent"]
assert sc["status"] == "ok" and sc["site"]["name"].startswith("ZZ-SMOKE-MCP-")
PY
    MCP_SMOKE_SITE_ID="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; print(json.load(open(os.environ["RESP_PATH"], encoding="utf-8"))["result"]["structuredContent"]["site"]["id"])')"
    record_result PASS POST "/mcp (tools/call create_site)" "200" "$code" "created ZZ-SMOKE-MCP site"
    del_code="$(http_call DELETE "$BASE/api/v1/sites/$MCP_SMOKE_SITE_ID" 60 bearer)"
    if [ "$del_code" = "204" ]; then
      MCP_SMOKE_SITE_ID=""
      record_result PASS DELETE "/api/v1/sites/{mcp_smoke_id} (cleanup)" "204" "$del_code" "deleted ZZ-SMOKE-MCP site"
    else
      record_result FAIL DELETE "/api/v1/sites/{mcp_smoke_id} (cleanup)" "204" "$del_code" "cleanup failed"
    fi
  else
    record_result FAIL POST "/mcp (tools/call create_site)" "200" "$code" "MCP create_site" "$CHECK_ERR"
  fi
else
  record_result SKIPPED POST "/mcp (tools/call create_site)" "200" "-" "WRITE=0 (mutating tool)"
fi

# ------------------------------------------------------------------------------
# Phase E: Write-only REST endpoints (gated by WRITE=1; change-password never run)
# ------------------------------------------------------------------------------
if [ "$WRITE" = "1" ]; then
  ts="$(date +%s)"
  cat > "$PAYLOAD_FILE" <<JSON
{"name":"ZZ-SMOKE-$ts","lat":21.5,"lon":91.9,"radius":1800,"count":6,"model":"g45","layoutDir":270}
JSON
  code="$(http_call POST "$BASE/api/v1/sites" 60 bearer "$PAYLOAD_FILE")"
  if run_py_check "$code" "201" <<'PY'; then
b = json.loads(raw)
assert b["name"].startswith("ZZ-SMOKE-") and len(b["turbines"]) == b["layoutInfo"]["placed"]
PY
    SMOKE_SITE_ID="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; print(json.load(open(os.environ["RESP_PATH"], encoding="utf-8"))["id"])')"
    record_result PASS POST "/api/v1/sites (ZZ-SMOKE)" "201" "$code" "created throwaway site"
  else
    record_result FAIL POST "/api/v1/sites (ZZ-SMOKE)" "201" "$code" "create throwaway site" "$CHECK_ERR"
  fi

  if [ -n "$SMOKE_SITE_ID" ]; then
    cat > "$PAYLOAD_FILE" <<'JSON'
{"radius":2200}
JSON
    code="$(http_call PATCH "$BASE/api/v1/sites/$SMOKE_SITE_ID" 60 bearer "$PAYLOAD_FILE")"
    if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b["radius"] == 2200
PY
      record_result PASS PATCH "/api/v1/sites/{site_id}" "200" "$code" "radius updated to 2200"
    else
      record_result FAIL PATCH "/api/v1/sites/{site_id}" "200" "$code" "patch site" "$CHECK_ERR"
    fi

    cat > "$PAYLOAD_FILE" <<'JSON'
[{"id":"T01","lat":21.5,"lon":91.9,"manual":false},{"id":"T02","lat":21.505,"lon":91.905,"manual":false}]
JSON
    code="$(http_call PUT "$BASE/api/v1/sites/$SMOKE_SITE_ID/turbines" 60 bearer "$PAYLOAD_FILE")"
    if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert [t["id"] for t in b] == ["T01", "T02"]
PY
      record_result PASS PUT "/api/v1/sites/{site_id}/turbines" "200" "$code" "replaced 2 turbines"
    else
      record_result FAIL PUT "/api/v1/sites/{site_id}/turbines" "200" "$code" "put turbines" "$CHECK_ERR"
    fi

    cat > "$PAYLOAD_FILE" <<'JSON'
{"lat":21.501,"lon":91.901}
JSON
    code="$(http_call PATCH "$BASE/api/v1/sites/$SMOKE_SITE_ID/turbines/T01" 60 bearer "$PAYLOAD_FILE")"
    if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b["id"] == "T01" and b["manual"] is True
PY
      record_result PASS PATCH "/api/v1/sites/{site_id}/turbines/{label}" "200" "$code" "T01 moved, manual=true"
    else
      record_result FAIL PATCH "/api/v1/sites/{site_id}/turbines/{label}" "200" "$code" "move turbine" "$CHECK_ERR"
    fi

    cat > "$PAYLOAD_FILE" <<'JSON'
{"keepManual":false}
JSON
    code="$(http_call POST "$BASE/api/v1/sites/$SMOKE_SITE_ID/layout/generate" 60 bearer "$PAYLOAD_FILE")"
    if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b["id"] == os.environ["SMOKE_SITE_ID"] and len(b["turbines"]) == b["layoutInfo"]["placed"]
PY
      record_result PASS POST "/api/v1/sites/{site_id}/layout/generate" "200" "$code" "regenerated layout"
    else
      record_result FAIL POST "/api/v1/sites/{site_id}/layout/generate" "200" "$code" "generate layout" "$CHECK_ERR"
    fi

    code="$(http_call DELETE "$BASE/api/v1/sites/$SMOKE_SITE_ID" 60 bearer)"
    if run_py_check "$code" "204" <<'PY'; then
assert raw == ""
PY
      check_404="$(http_call GET "$BASE/api/v1/sites/$SMOKE_SITE_ID" 60 bearer)"
      if [ "$check_404" = "404" ]; then
        SMOKE_SITE_ID=""
        record_result PASS DELETE "/api/v1/sites/{site_id}" "204" "$code" "deleted ZZ-SMOKE site (404 confirmed)"
      else
        record_result FAIL DELETE "/api/v1/sites/{site_id}" "204" "$code" "post-delete GET returned $check_404"
      fi
    else
      record_result FAIL DELETE "/api/v1/sites/{site_id}" "204" "$code" "delete site" "$CHECK_ERR"
    fi
  fi

  REFRESH_TOKEN="$REFRESH_TOKEN" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({"refreshToken": os.environ["REFRESH_TOKEN"]}))
PY
  code="$(http_call POST "$BASE/api/v1/auth/refresh" 60 none "$PAYLOAD_FILE")"
  : > "$PAYLOAD_FILE"
  if run_py_check "$code" "200" <<'PY'; then
b = json.loads(raw)
assert b["accessToken"] and b["refreshToken"]
PY
    TOKEN="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; print(json.load(open(os.environ["RESP_PATH"], encoding="utf-8"))["accessToken"])')"
    REFRESH_TOKEN="$(RESP_PATH="$RESP_FILE" python3 -c 'import json,os; print(json.load(open(os.environ["RESP_PATH"], encoding="utf-8"))["refreshToken"])')"
    record_result PASS POST "/api/v1/auth/refresh" "200" "$code" "rotated token pair"
  else
    record_result FAIL POST "/api/v1/auth/refresh" "200" "$code" "refresh token" "$CHECK_ERR"
  fi

  REFRESH_TOKEN="$REFRESH_TOKEN" python3 - <<'PY' > "$PAYLOAD_FILE"
import json, os
print(json.dumps({"refreshToken": os.environ["REFRESH_TOKEN"]}))
PY
  code="$(http_call POST "$BASE/api/v1/auth/logout" 60 bearer "$PAYLOAD_FILE")"
  : > "$PAYLOAD_FILE"
  if run_py_check "$code" "204" <<'PY'; then
assert raw == ""
PY
    record_result PASS POST "/api/v1/auth/logout" "204" "$code" "revoked refresh token"
  else
    record_result FAIL POST "/api/v1/auth/logout" "204" "$code" "logout" "$CHECK_ERR"
  fi
else
  record_result SKIPPED POST "/api/v1/sites" "201" "-" "WRITE=0"
  record_result SKIPPED PATCH "/api/v1/sites/{site_id}" "200" "-" "WRITE=0"
  record_result SKIPPED PUT "/api/v1/sites/{site_id}/turbines" "200" "-" "WRITE=0"
  record_result SKIPPED PATCH "/api/v1/sites/{site_id}/turbines/{label}" "200" "-" "WRITE=0"
  record_result SKIPPED POST "/api/v1/sites/{site_id}/layout/generate" "200" "-" "WRITE=0"
  record_result SKIPPED DELETE "/api/v1/sites/{site_id}" "204" "-" "WRITE=0"
  record_result SKIPPED POST "/api/v1/auth/refresh" "200" "-" "WRITE=0"
  record_result SKIPPED POST "/api/v1/auth/logout" "204" "-" "WRITE=0"
fi

record_result SKIPPED POST "/api/v1/auth/change-password" "204" "-" "never run by policy"

print_summary
for line in "${SUMMARY_LINES[@]}"; do
  echo "  $line"
done

if [ "$FAILED" -gt 0 ]; then
  exit 1
fi
exit 0
