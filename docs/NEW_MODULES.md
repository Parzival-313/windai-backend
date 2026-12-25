# New modules (December 2026)

Everything here is optional at runtime: the API boots and `/health` is unchanged when Neo4j or the
lake is missing. Missing pieces return typed errors (`GRAPH_UNAVAILABLE`, `LAKE_UNAVAILABLE`,
`QUERY_NOT_ALLOWED`), never an invented answer.

| Module | Where | Tested how |
|---|---|---|
| IRR in the financial node | `app/services/financial_service.py` (`irr`, `irr_note` in each scenario) | unit tests, hand-calculated cases, NPV at IRR is about 0 |
| Simulated anomaly lab | `POST /api/v1/sites/{id}/anomaly-lab` | 16 tests; output is always labelled `simulated: true` |
| Delta Lake + DuckDB lakehouse | `app/lake/`, `/api/v1/analytics/*`, `scripts/build_lake.py` | real Delta tables built in tests (time travel, compare, SQL guard) |
| Neo4j knowledge graph | `app/graph/`, `python -m app.cli load-graph` | **fake driver only**; Cypher not run against a live Neo4j yet |
| 4 more MCP servers | `app/mcp_servers/`, mounted at `/mcp/graph`, `/mcp/lakehouse`, `/mcp/forecast`, `/mcp/finance` | auth on every mount, tool lists, errors, REST parity |
| PydanticAI typed brief | `app/agents/pydantic_agent.py`, `POST /api/v1/agents/analyze` | scripted fake model; numbers validated against tools |
| OpenAI Agents SDK triage + handoffs | `app/agents/handoff_agent.py`, `POST /api/v1/chat/handoff` | scripted fake model; 5 specialists, tracing off |
| smolagents `ToolCallingAgent` | `app/agents/anomaly_agent.py`, `POST /api/v1/anomaly-lab/explain` | scripted fake model; no `CodeAgent` (grep test) |
| DSPy (offline) | `scripts/optimize_summary.py`, `app/agents/summary_metric.py`, optional `SUMMARY_PROMPT_FILE` | metric unit-tested; **optimizer itself not run** (needs your Groq key + DB) |
| `GET /health/components` | graph and lake state (`ok`, `down`, `not_configured`) | test |
| n8n workflow | `docs/n8n/`, `docs/N8N_GUIDE.md` | JSON validated; **not executed** (needs your n8n and Telegram bot) |

## MCP servers (5 built, all Streamable HTTP, Python MCP SDK `MCPServer`, Bearer JWT)

| Path | Tools |
|---|---|
| `/mcp` | list_sites, list_turbine_classes, create_site, get_site_resource, estimate_yield, search_docs, rank_sites, and seven site-design tools (14, see `api/site-design.md`) |
| `/mcp/graph` | graph_site_context, graph_find_layout_conflicts, graph_nearest_reference_sites, graph_run_cypher_readonly (4) |
| `/mcp/lakehouse` | lake_list_tables, lake_table_history, lake_site_climatology, lake_rank_sites, lake_compare_versions, lake_query_readonly (6) |
| `/mcp/forecast` | forecast_site_wind, forecast_expected_generation (2) |
| `/mcp/finance` | finance_site_economics, finance_scenario, finance_sensitivity (3) |

All tools are read-only (`finance_*`, `forecast_*`, `lake_*`, `graph_*`), call the same service layer as
the REST API, and never touch the database directly except through that layer.

## Safety rules implemented

- Lake SQL: one SELECT or WITH statement, no file functions, no COPY/ATTACH/PRAGMA/SET, external
  access disabled in DuckDB, 256 MB memory, 5 s timeout, 1000 rows.
- Graph Cypher: public reference data only (labels `ReferenceSite`, `TurbineClass`); no
  relationships, writes, CALL, subqueries, `labels()`. User sites are reachable only through
  owner-scoped tools.
- Every result carries "demo screening data, not bankable".

## Known limits (state these honestly)

- The Neo4j Cypher in `app/graph/loader.py` and `service.py` has not run against a real server.
  First thing to do on your side: start `docker compose --profile graph up neo4j` (or Aura),
  set `NEO4J_*`, run `python -m app.cli load-graph`, then call `graph_site_context`.
- The lakehouse in the repo holds the 40 reference sites (30 labelled US, 10 Bangladesh with no
  measured generation) and their quarterly wind speeds. The two table versions are a staged load,
  not real project history. BoB grid and ERA5 tables appear only after you pass Parquet files to
  `scripts/build_lake.py`.
- The anomaly lab simulates one turbine; slow drifts are only partly detected, by design shown in
  its precision/recall.
- No local LLM and no semantic/contextual chunking: RAG chunking is heading-aware with overlap.

## Agent frameworks: what is and is not proven

- LangGraph (the advisor), PydanticAI, OpenAI Agents SDK and smolagents are implemented and covered
  by tests that use scripted fake models, so the wiring, routing, owner scoping, honest tool errors
  and the deterministic output guards are verified. The first run with
  real Groq models was on 18 December 2026 (see `PROGRESS.md`).
- All agents call `app/agents/tools.py` (the same services as REST and MCP) in-process. They do not
  go through the `/mcp/*` HTTP endpoints; the MCP servers are separate, for external clients.
- DSPy is only claimable after `scripts/optimize_summary.py` prints a held-out improvement.
- The libraries are an optional extra (`uv sync --extra agents`, Docker `--build-arg INSTALL_AGENTS=1`).
  Importing all three adds about 90 MB to the idle process (measured, 177 MB to 263 MB); a run
  uses more. Check the 512 MB Render limit before enabling them in production.
- smolagents uses the OpenAI-compatible Groq endpoint, not LiteLLM, to keep the footprint down.
- Models: the first entry of `GROQ_MODELS` is used (no multi-model fallback for agents).

## Test fixture note
`tests/fixtures/AeolusAi.reference.html` is a frozen copy of the original single-file frontend. The Python layout and
turbine-power ports are compared against JavaScript cut out of it (`make_layout_fixture.mjs`, `make_turbine_fixture.mjs`).
It is a test input only; the shipped frontend is the modular `frontend/` folder.


## Advisor deep analysis (LangGraph financial + compare steps with LLM)
`POST /api/v1/advisor` accepts `"deep_analysis": true` (default `false`, so existing calls and the 2-call budget are unchanged).
Then the **financial** and **compare** nodes each make one extra, guarded LLM call (4 LLM calls in total):

- **Financial** (`financial.llm_commentary`): code computes a sensitivity grid per site (capex +/-20%, tariff +/-20%,
  discount rate +/-4 points, a combined downside and upside) with LCOE, NPV and IRR for the physics and ML scenarios, plus the
  exact break-even tariff. The LLM explains it.
- **Compare** (`comparison.llm_commentary`): code benchmarks each site against the 10 Bangladesh reference sites and the 30
  labelled international (US EIA-923) sites: percentile of wind speed and capacity factor, and the 3 nearest peers per group.
  The LLM explains it.
- **Guards:** the commentary must carry the disclaimer and may not state a number that is not in the facts. A failure is returned
  as `financial_insight` / `comparison_insight` with `status: "failed"` and an `error_code`; there is no substitute text and the
  other insight and the main answer are unaffected. `facts` is returned so every number can be checked.
- **Limits you must state:** there is no live market data (tariffs, capex, interest rates are the illustrative assumptions in
  `app/data/financial_assumptions.json` or your overrides). Current world conditions can only be explored by changing the
  assumptions; the LLM may mention general drivers in words only. International peers are US wind farms (resource and screening
  yield comparison, not economics or policy). Adding real international sites later means adding rows to `reference_sites.json`.
- Tests: `tests/test_advisor_api.py` (5 deep-analysis tests, scripted fake model). Screen: AI agents -> "Advisor workflow (LangGraph)".
