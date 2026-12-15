# PROGRESS — Shadman, backend expansion (Blueprint v2)

Plan: `docs/PLAN_EXPANSION_SHADMAN.md`. Branch: `feat/shadman-backend`.
States: "not started", "built, awaiting commit", "done".

Commit policy (Shadman, 2026-12-15): no commit after each step. One commit and one push after all
steps are built. Until then "built, awaiting commit" is the final state of a built step.

| Step | What | State |
|---|---|---|
| STEP 0 | Plan and progress files | built, awaiting commit (files untracked on purpose) |
| SB1 | 3 MCP tools: `estimate_yield`, `search_docs`, `rank_sites` | built, awaiting commit |

Re-check 2026-12-15 (all steps built, nothing rebuilt): `ruff check app tests alembic scripts`
passed, `ruff format --check` on the 5 SB1 Python files passed, full `pytest` 600 passed
(54 in `tests/test_mcp_yield_docs_rank.py`). Next: Shadman makes the single commit and push.

Second re-check 2026-12-15 (nothing rebuilt, no code changed): same results, `ruff check` all
passed, 5 files already formatted, `pytest` 600 passed, 54 passed in the SB1 test file, Postman
collection JSON parses. Single commit not yet in `git log`.

Third re-check 2026-12-15 (nothing rebuilt, no code changed): `ruff check` all passed, 5 files
already formatted, `pytest` 600 passed, 54 passed in the SB1 test file, Postman JSON parses.

Fourth re-check 2026-12-15 (nothing rebuilt, no code changed): `ruff check` all passed, 5 files
already formatted, `pytest` 600 passed, 54 passed in the SB1 test file, Postman JSON parses.
Single commit still not in `git log`.

Fifth re-check 2026-12-15 (nothing rebuilt, no code changed): `ruff check` all passed, 5 files
already formatted, `pytest` 600 passed / 0 failed (the pytest config hides the summary line, so
counted from the progress output), 54 passed in the SB1 test file, Postman JSON parses.
Single commit still not in `git log`.

Sixth re-check 2026-12-15 (nothing rebuilt, no code changed): `ruff check` all passed, 5 files
already formatted, `pytest` 600 passed / 0 failed (counted from the progress output), 54 passed
in the SB1 test file. Single commit still not in `git log`.

Reported, not fixed (outside SB1): `ruff check .` fails on the tracked root file `test.py`
(W292, no newline at end of file). Not touched by this work.

## Fixes made during testing

SB1 (all in my own new code or caused by my own command; no existing behaviour was changed):

1. `tests/test_mcp_yield_docs_rank.py`: the Postman body check expected `{{docsQuery}}` as the
   `search_docs` query, but the request uses the literal `capacity factor`. Fixed the test.
2. `tests/test_mcp_yield_docs_rank.py`: ruff flagged `NEW_TOOLS <= set(tools)`; rewritten as
   `set(tools) >= NEW_TOOLS`.
3. `app/mcp_server.py`: the `sort_by` argument of `rank_sites` had no description in its input
   schema (found by my schema test). Added one (`SortByArg`).
4. Mistake: I ran `ruff format app`, which reformatted 8 unrelated files (`app/api/routers/sites.py`,
   `app/core/memory.py`, `app/schemas/advisor.py`, `app/services/advisor_service.py`,
   `app/services/chat_service.py`, `app/services/ml_service.py`, `app/services/ranking_service.py`,
   `app/services/what_if_service.py`). I restored exactly those 8 files with `git restore`.
   `git status` now shows only the SB1 files.
5. Three existing tests pinned the Postman list or the tool list and were changed minimally
   (before/after in the SB1 final message): `EXPECTED_TOOLS` in `tests/test_mcp_inspector.py`
   (4 to 7 names), the tail check in `tests/test_mcp_antigravity.py`, and the "S7 is last" check
   in `tests/test_mcp_site_resource.py`.
