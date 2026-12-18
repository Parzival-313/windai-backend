# AEOLUS (WindAI) — Pallab Backend Expansion Progress

- **Plan:** `docs/PLAN_EXPANSION_PALLAB.md`
- **Source of truth:** `docs/AEOLUS_BLUEPRINT_V2.md`

## Step Checklist

| Step | Description | Branch | State |
|---|---|---|---|
| **STEP 0** | Backend expansion plan and progress docs | `docs/expansion-plan-pallab-backend` | done |
| **PB1** | LangGraph advisor with the Technical node | `feat/advisor-technical` | done |
| **PB2** | Financial node | `feat/advisor-financial` | done |
| **PB3** | Reporting node | `feat/advisor-reporting` | done |
| **PB4** | Wind forecast | `feat/wind-forecast` | built, awaiting commit |

## Fixes made during testing

- **PB1 (`app/services/advisor_service.py`, `tests/test_advisor_api.py`, `tests/test_p9_handoff.py`) — Ruff `E501` / `SIM117`:** Initial `uv run ruff check app tests scripts` failed with 4 `E501` line-length violations (`>100` chars) and 1 `SIM117` nested `with` statement. Wrapped the long lines and combined the `with` statement so ruff passes cleanly.
- **PB1 (`tests/test_advisor_api.py`) — `test_advisor_memory_logging_startup_and_first_call_only` (`caplog` vs `configure_logging`):** `create_app()` calls `configure_logging()` which replaces `root.handlers[:]`, stripping pytest's `caplog` handler so `caplog.records` was empty even though JSON `"process memory"` lines were written to `stdout`. Updated the test to read and parse JSON log lines via `capsys`.
- **PB2 (`tests/test_financial_service.py`) — `test_hand_calculated_lcoe_and_npv_exact_arithmetic`:** Initial test had a transcription error in the ML scenario's 3-year discounted cash-flow sum (`-165,031,213.71` / `17,704.79` instead of the exact arithmetic `-165,030,052.59` / `17,704.78`). Corrected the ML expected values and step-by-step arithmetic comment in the test.
- **PB2 (`tests/test_advisor_api.py`) — `test_advisor_financial_zero_turbines_gives_null_lcoe`:** `POST /api/v1/sites` uses `lat`, `lon`, and `model` (not `centerLat`/`centerLon`/`turbineClassId`), and `PUT /api/v1/sites/{site_id}/turbines` with `[]` clears turbines to 0. Updated the test payload and cleared turbines to test the 0-turbine LCOE-null case.
- **PB3 (`app/reports/advisor_report.py`, `tests/test_advisor_reporting.py`) — Ruff `E501`:** Initial `uv run ruff check app tests scripts` failed with 9 `E501` line-length violations (`>100` chars: 2 in `advisor_report.py`, 7 in `test_advisor_reporting.py`). Wrapped the long string literals and assertions so ruff passes cleanly.
- **PB3 (`tests/test_advisor_reporting.py`) — `test_advisor_report_omits_missing_and_failed_sections_without_placeholders`:** `monkeypatch.undo()` undid the `fake_groq` fixture's `advisor_router._client` patch as well as the `financial_service` patch, causing Case 3 to fail with `503 CHAT_UNAVAILABLE`. Scoped the per-case `financial_service` monkeypatches inside `with monkeypatch.context() as m:` so `fake_groq` remains active across all cases.
- **PB4 (`app/services/forecast_service.py`, `tests/test_forecast_api.py`) — Ruff `E501` / `F401`:** Initial `uv run ruff check app tests scripts` failed with 1 `E501` line-length violation (`102 > 100` on a comment in `forecast_service.py`) and 1 unused `pytest` import (`F401`) in `test_forecast_api.py`. Wrapped the comment and removed the unused import.
- **PB4 (`app/schemas/forecast.py`) — `ForecastHours` query string coercion:** `tests/test_forecast_api.py::test_forecast_24_48_72_hours_matches_power_curve_and_height_metadata` failed on `?hours=48` with `422 VALIDATION_ERROR` (`literal_error`) because Pydantic v2 `Literal[24, 48, 72]` does not coerce query string `"48"` to `int` on its own. Added `BeforeValidator(_coerce_query_int)` to `ForecastHours` in `app/schemas/forecast.py` so valid integer strings (`"24"`, `"48"`, `"72"`) coerce cleanly while invalid values still return `422 VALIDATION_ERROR` and OpenAPI keeps `enum: [24, 48, 72]`.
- **PB4 (`docs/postman/postman_collection.json`) — Stale PB1/PB2 advisor test scripts:** With Pallab's explicit approval during smoke-test verification, updated `"Run Advisor (Technical, Supplied Site)"` (changed exact-keys assertion to `include.all.keys(..., 'report', ...)` and removed `not.have.property('financial')`) and `"Run Advisor (Financial, Supplied Site with Overrides)"` (removed `not.have.property('report')`) so the full Postman collection passes against the completed PB1–PB3 advisor response shape.
- **PB3/Smoke test (`app/services/advisor_service.py`, `app/reports/advisor_report.py`, `tests/test_advisor_reporting.py`) — Bangla narrative truncation:** During live smoke test `3b`, Bangla advisor narrative truncated mid-sentence at `ANSWER_MAX_TOKENS = 700` (Bangla tokens + reasoning tokens exceeded 700). Raised `ANSWER_MAX_TOKENS` to `1600`, added a concise-completion rule in `build_narrative_messages`, and asserted `max_tokens == advisor_service.ANSWER_MAX_TOKENS` (`>= 1400`) in `test_advisor_bilingual_narrative_and_max_two_llm_calls`.
