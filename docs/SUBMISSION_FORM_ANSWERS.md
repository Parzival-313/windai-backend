# Submission form: accurate answers (checked against the code)

**GitHub repo URL:** https://github.com/izaz-omne/Aeolus-AI/tree/feat/online-ready (branch `feat/online-ready`).

**Status of the 28-item list.** Built and tested: technical, financial (LCOE, NPV, IRR) and reporting
agents; Open-Meteo forecast with Redis cache; anomaly lab (simulated); Delta lakehouse; Neo4j layer;
5 MCP servers. Built but not run by me: n8n workflow (needs your n8n), Neo4j against a live server.
Built, tested with fake models, first run with real Groq models on 18 December 2026 (see `PROGRESS.md`): PydanticAI, OpenAI Agents SDK, smolagents.
Built, NOT yet run: the DSPy optimizer (claim it only after the results file shows a held-out gain).
Not built: local LLM, semantic/contextual chunking. Do not claim those.

## Basics
- **Graph DB:** Neo4j (Aura in production, docker for local). Nodes: Site, Turbine, TurbineClass,
  ReferenceSite; relationships USES_CLASS, MATCHED_REFERENCE, HAS_TURBINE.
- **Vector DB:** PostgreSQL 16 + pgvector (768-d Gemini `gemini-embedding-001`), 10 knowledge docs.
- **Warehouse / lakehouse:** Delta Lake (delta-rs) tables queried with DuckDB; time travel and version compare.
- **Relational / geo:** PostgreSQL + PostGIS, SQLAlchemy 2, Alembic (7 migrations).
- **Cache / queue:** Redis, Celery worker.
- **Scrapers:** one reader for the public hourly log of Power Grid Bangladesh. Other data comes from Open-Meteo (forecast) and ERA5 (offline, via ARCO).
- **MCP servers (built):** 5. Transport: Streamable HTTP, stateless, Bearer JWT. SDK: official Python
  MCP SDK `MCPServer` (formerly exposed as FastMCP), not the separate FastMCP package.
- **Non-AI analytics:** physics Weibull + power-curve yield, LCOE/NPV/IRR, median/MAD anomaly detector.
- **AI/ML:** LangGraph advisor (5-node workflow: understand, technical, financial, compare, report; 2 LLM steps by default, 4 with deep analysis, where financial and compare add guarded commentary over sensitivity and peer-benchmark facts computed in code) on Groq
  (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`); log-linear ML correction of ERA5 yield.
- **Visualization:** the web frontend (Aeolus-AI) with charts from the API.
- **Automation:** n8n (self-hosted) daily screening to Telegram, plus the REST API.

## AI details
- **RAG:** yes. Embedding + pgvector similarity search over `rag_docs/`, exposed as REST and MCP `search_docs`.
- **Contextual RAG / semantic chunking:** **no.** Chunking is heading-aware with paragraph splitting and overlap.
- **Token optimization:** `MAX_TOOL_ROUNDS=4`, capped answer tokens, structured tool results instead of
  raw tables, row caps on SQL/Cypher tools. No prompt-compression library.
- **Local LLM:** none (all LLM calls go to Groq).
- **Agentic frameworks:** LangGraph (advisor), PydanticAI (typed brief), OpenAI Agents SDK (triage + handoffs, on Groq, tracing off), smolagents (`ToolCallingAgent`, never `CodeAgent`). DSPy: offline prompt optimisation, tick only after you run it and it improves the held-out score.
- **LLM usage commentary:** the LLM writes the narrative and routes tools; every number comes from
  deterministic services (yield, financial, forecast), so the LLM cannot change them.

## Build provenance
- MCP usage disclosed: the servers were built with the Python MCP SDK and tested with MCP Inspector and
  Antigravity (`docs/MCP_CONNECT_ANTIGRAVITY.md`). Permissions: tools that read and tools that create sites; none deletes a site by itself. Bearer JWT, owner-scoped,
  no raw DB access, no secrets exposed.
- Deployment: Docker (Dockerfile, compose), Render for the API, Neon Postgres.
