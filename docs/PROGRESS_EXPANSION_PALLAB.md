# AEOLUS (WindAI) — Pallab Backend Expansion Progress

- **Plan:** `docs/PLAN_EXPANSION_PALLAB.md`
- **Source of truth:** `docs/AEOLUS_BLUEPRINT_V2.md`

## Step Checklist

| Step | Description | Branch | State |
|---|---|---|---|
| **STEP 0** | Backend expansion plan and progress docs | `docs/expansion-plan-pallab-backend` | done |
| **PB1** | LangGraph advisor with the Technical node | `feat/advisor-technical` | built, awaiting commit |
| **PB2** | Financial node | `feat/advisor-financial` | not started |
| **PB3** | Reporting node | `feat/advisor-reporting` | not started |
| **PB4** | Wind forecast | `feat/wind-forecast` | not started |

## Fixes made during testing

- **PB1 (`app/services/advisor_service.py`, `tests/test_advisor_api.py`, `tests/test_p9_handoff.py`) — Ruff `E501` / `SIM117`:** Initial `uv run ruff check app tests scripts` failed with 4 `E501` line-length violations (`>100` chars) and 1 `SIM117` nested `with` statement. Wrapped the long lines and combined the `with` statement so ruff passes cleanly.
- **PB1 (`tests/test_advisor_api.py`) — `test_advisor_memory_logging_startup_and_first_call_only` (`caplog` vs `configure_logging`):** `create_app()` calls `configure_logging()` which replaces `root.handlers[:]`, stripping pytest's `caplog` handler so `caplog.records` was empty even though JSON `"process memory"` lines were written to `stdout`. Updated the test to read and parse JSON log lines via `capsys`.
