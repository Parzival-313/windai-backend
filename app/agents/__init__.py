"""Agent frameworks on top of the AEOLUS service layer (all optional at runtime).

    pydantic_agent.py  PydanticAI         POST /api/v1/agents/analyze
    handoff_agent.py   OpenAI Agents SDK  POST /api/v1/chat/handoff
    anomaly_agent.py   smolagents         POST /api/v1/anomaly-lab/explain

The LangGraph advisor is `app/services/advisor_service.py`; DSPy is offline
(`scripts/optimize_summary.py`).

Install with `uv sync --extra agents`. The libraries are imported lazily, so the API boots without
them and a call answers `503 AGENTS_UNAVAILABLE`. All agents use `tools.ToolBox`: the same
owner-scoped service calls as REST and the MCP servers, so no agent computes or invents a number.
"""
