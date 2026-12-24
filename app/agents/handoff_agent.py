"""OpenAI Agents SDK: a triage agent that hands the question to a specialist
(`POST /api/v1/chat/handoff`). Runs on Groq through its OpenAI-compatible endpoint; tracing is
disabled so no prompt is sent to OpenAI. The specialists use `tools.ToolBox` (the same service
calls as the MCP servers, in-process, for the calling user only).
"""

import asyncio
import contextlib
from typing import Any

from pydantic import BaseModel

from app.agents import common
from app.agents.common import RunRecord, guard_answer, site_args
from app.agents.tools import ToolBox
from app.core.errors import AgentOutputInvalidError, AgentTimeoutError, AppError
from app.schemas.resource import DEMO_DISCLAIMER

TRIAGE_RULES = (
    "You are the AEOLUS triage agent. You NEVER answer data questions yourself: hand off to one "
    "specialist.\n- site_agent: a site's wind resource or yield.\n- analytics_agent: rankings of "
    "reference sites, climatology, turbine layout conflicts.\n- finance_agent: LCOE, NPV, IRR, "
    "short-term forecast and expected generation.\n- docs_agent: methodology, assumptions, "
    "how AEOLUS works.\n- design_agent: suggest, create, vary ('edit'), merge or delete sites, "
    "e.g. 'create the best site in the Bay of Bengal'.\nIf the question is not about "
    "wind-energy screening, say it is out of scope."
)


def _specialist(name: str, job: str) -> str:
    # Without the first line a real model reads the "transfer_to_<name>" step in the history as
    # someone else taking over, and replies with only the disclaimer (seen with gpt-oss on Groq).
    return (
        f"You are {name}. The user's question has already been handed over to you: you "
        "answer it now, yourself. Call your tools first, then answer from their results.\n"
        f"{job}\n" + common.COMMON_RULES
    )


SITE_RULES = _specialist(
    "site_agent", "You answer questions about one site's wind resource and yield."
)
ANALYTICS_RULES = _specialist(
    "analytics_agent", "You answer ranking, climatology and layout-conflict questions."
)
FINANCE_RULES = _specialist(
    "finance_agent",
    "You answer finance and forecast questions (illustrative BDT assumptions: say so).",
)
DOCS_RULES = _specialist(
    "docs_agent", "You answer methodology questions using only search_docs results."
)

DESIGN_RULES = _specialist(
    "design_agent",
    "You suggest and create sites. You never edit or delete an existing site: to 'edit' one "
    "call create_site_variant (a new site), to merge call merge_sites (a new site; the "
    "originals stay), to delete call propose_delete_site (only a proposal, for sites the "
    "assistant made; the user applies it). suggest_locations and "
    "create_best_site search every ~5 km sea cell of Bangladesh's waters (wind, depth, coast, "
    "borders, cyclones): say why the top place wins and what was not checked (data_note). "
    "check_location judges one place or coordinate. For a capacity or a budget pass target_mw "
    "or budget_bdt (BDT; ask if the "
    "user gave another currency); never compute the count or cost yourself, and say the cost "
    "per MW is an illustrative assumption. Report the new site's name, turbine class, count "
    "and its physics "
    "(conservative) and ML (upper-range) yield, and any warnings.",
)

SPECIALISTS = ("site_agent", "analytics_agent", "finance_agent", "docs_agent", "design_agent")


class Message(BaseModel):
    role: str
    content: str


class HandoffOut(BaseModel):
    answer: str
    handled_by: str
    tools_called: list[dict[str, Any]]
    model_used: str
    # sites the design agent created and delete proposals, for the app (same shape as the
    # chat stream's `site_action`)
    site_actions: list[dict[str, Any]] = []
    disclaimer: str = DEMO_DISCLAIMER


def _load() -> Any:
    try:
        import agents
    except ImportError as exc:
        raise common.missing("openai-agents", exc) from exc
    return agents


def build_model(name: str | None = None) -> tuple[Any, str]:
    """Groq model `name` (default: the first of GROQ_MODELS); 503 without a key."""
    agents = _load()
    from openai import AsyncOpenAI

    key, name = common.model_name_or_first(name)
    client = AsyncOpenAI(base_url=common.GROQ_OPENAI_BASE_URL, api_key=key, max_retries=0)
    return agents.OpenAIChatCompletionsModel(model=name, openai_client=client), name


def build_triage(model: Any, box: ToolBox) -> Any:
    agents = _load()
    agents.set_tracing_disabled(True)
    ft = agents.function_tool

    # Groq rejects a *strict* tool whose schema has no properties ("'required' present but
    # 'properties' is missing"), so the argument-less tools (list_sites, the handoffs) are
    # sent non-strict. Tools with arguments stay strict.
    @ft(name_override="list_sites", strict_mode=False)
    def list_sites() -> dict[str, Any]:
        """List the user's saved sites."""
        return box.call("list_sites")

    @ft(name_override="site_resource")
    def site_resource(site: str) -> dict[str, Any]:
        """Wind resource of one site. `site` is its name or id."""
        return box.call("site_resource", **site_args(site))

    @ft(name_override="estimate_yield")
    def estimate_yield(site: str) -> dict[str, Any]:
        """Physics and ML-corrected yield of one site. `site` is its name or id."""
        return box.call("estimate_yield", **site_args(site))

    @ft(name_override="lake_rank")
    def lake_rank(metric: str, state: str) -> dict[str, Any]:
        """Rank reference sites by metric (mean_ws_ms, weibull_a, monthly_std_ms, physics_cf,
        physics_aep_mwh or air_density). state is a 2-letter code such as BD, or empty."""
        return box.call("lake_rank", metric=metric, state=state)

    @ft(name_override="lake_climatology")
    def lake_climatology(code: str) -> dict[str, Any]:
        """Climatology of a reference site by code, e.g. cox_bazar."""
        return box.call("lake_climatology", code=code)

    @ft(name_override="layout_conflicts")
    def layout_conflicts(site: str) -> dict[str, Any]:
        """Turbine pairs of one site that are too close together (graph database)."""
        return box.call("layout_conflicts", **site_args(site))

    @ft(name_override="site_finance")
    def site_finance(site: str) -> dict[str, Any]:
        """LCOE, NPV and IRR (BDT, illustrative assumptions) of one site."""
        return box.call("site_finance", **site_args(site))

    @ft(name_override="forecast")
    def forecast(site: str, hours: int) -> dict[str, Any]:
        """Wind forecast and expected generation for 24, 48 or 72 hours."""
        return box.call("forecast", hours=hours, **site_args(site))

    @ft(name_override="search_docs")
    def search_docs(query: str) -> dict[str, Any]:
        """Search the AEOLUS methodology documents."""
        return box.call("search_docs", query=query)

    @ft(name_override="suggest_locations")
    def suggest_locations(
        region: str,
        near: str = "",
        priority: str = "",
        max_depth_m: float = 0,
        target_mw: float = 0,
        budget_bdt: float = 0,
    ) -> dict[str, Any]:
        """Search the sea for the best places for a new site. Saves nothing.
        region: bay_of_bengal, chittagong_coast, southern_tip or bangladesh.
        near: a coastal place or saved site to search around instead, or empty.
        priority: balanced, energy, near_shore, shallow or fewer_cyclones; empty = balanced.
        max_depth_m: 0 = 50 (fixed foundations); up to 1000 for floating turbines.
        target_mw: capacity wanted, 0 = none. budget_bdt: most to spend in BDT, 0 = none."""
        return box.call(
            "suggest_locations",
            region=region,
            near=near,
            priority=priority,
            max_depth_m=max_depth_m,
            target_mw=target_mw,
            budget_bdt=budget_bdt,
        )

    @ft(name_override="check_location")
    def check_location(near: str, lat: float = 0, lon: float = 0) -> dict[str, Any]:
        """Check one place: depth, distance to the coast, cautions and yield. Saves nothing.
        near: a coastal place or saved site; or empty and give lat and lon."""
        return box.call("check_location", near=near, lat=lat, lon=lon)

    @ft(name_override="suggest_site_changes")
    def suggest_site_changes(site: str) -> dict[str, Any]:
        """Suggested changes (turbine class, nearby location) for one site. Saves nothing."""
        return box.call("suggest_site_changes", **site_args(site))

    @ft(name_override="create_best_site")
    def create_best_site(
        region: str,
        turbine_class_id: str,
        near: str = "",
        priority: str = "",
        max_depth_m: float = 0,
        target_mw: float = 0,
        budget_bdt: float = 0,
    ) -> dict[str, Any]:
        """Search the sea and create a NEW site at the best place (arguments: suggest_locations).
        turbine_class_id: e.g. g62, or empty to let the tool choose.
        target_mw: capacity wanted, 0 = none. budget_bdt: most to spend in BDT, 0 = none."""
        return box.call(
            "create_best_site",
            region=region,
            near=near,
            priority=priority,
            max_depth_m=max_depth_m,
            turbine_class_id=turbine_class_id,
            target_mw=target_mw,
            budget_bdt=budget_bdt,
        )

    @ft(name_override="create_site_variant")
    def create_site_variant(site: str, turbine_class_id: str, count: int) -> dict[str, Any]:
        """'Edit' a site safely: a NEW site copied from `site` with another turbine class
        (empty = keep) and/or turbine count (0 = keep). The original is not changed."""
        return box.call(
            "create_site_variant", turbine_class_id=turbine_class_id, count=count, **site_args(site)
        )

    @ft(name_override="merge_sites")
    def merge_sites(sites: list[str], turbine_class_id: str) -> dict[str, Any]:
        """A NEW site with the turbines of 2-5 nearby sites (names or ids); the originals stay.
        turbine_class_id: needed only when the sites use different classes, else empty."""
        return box.call("merge_sites", sites=sites, turbine_class_id=turbine_class_id)

    @ft(name_override="propose_delete_site")
    def propose_delete_site(site: str) -> dict[str, Any]:
        """Propose deleting a site the assistant created. Nothing is deleted: the user must
        apply the proposal in the app."""
        return box.call("propose_delete_site", **site_args(site))

    A = agents.Agent

    site = A(
        name="site_agent",
        model=model,
        instructions=SITE_RULES,
        tools=[list_sites, site_resource, estimate_yield],
        handoff_description="Wind resource and yield of a site",
    )
    analytics = A(
        name="analytics_agent",
        model=model,
        instructions=ANALYTICS_RULES,
        tools=[list_sites, lake_rank, lake_climatology, layout_conflicts],
        handoff_description="Rankings, climatology, layout conflicts",
    )
    finance = A(
        name="finance_agent",
        model=model,
        instructions=FINANCE_RULES,
        tools=[list_sites, site_finance, forecast],
        handoff_description="LCOE, NPV, IRR, forecast",
    )
    docs = A(
        name="docs_agent",
        model=model,
        instructions=DOCS_RULES,
        tools=[search_docs],
        handoff_description="Methodology and assumptions",
    )
    design = A(
        name="design_agent",
        model=model,
        instructions=DESIGN_RULES,
        tools=[
            list_sites,
            suggest_locations,
            check_location,
            suggest_site_changes,
            create_best_site,
            create_site_variant,
            merge_sites,
            propose_delete_site,
        ],
        handoff_description="Suggest, create, vary, merge or delete sites",
    )
    return A(
        name="triage_agent",
        model=model,
        instructions=TRIAGE_RULES,
        handoffs=[_handoff(agents, a) for a in (site, analytics, finance, docs, design)],
    )


def _handoff(agents: Any, target: Any) -> Any:
    """A handoff tool for `target` (no arguments), sent non-strict; see list_sites above."""
    import dataclasses

    return dataclasses.replace(agents.handoff(target), strict_json_schema=False)


def run_handoff(
    user_id: Any,
    messages: list[Message],
    model: Any = None,
    model_name: str = "",
    site_hint: str | None = None,
) -> HandoffOut:
    _load()
    if model is not None:
        return _run_handoff(user_id, messages, model, model_name, site_hint)
    return common.with_model_fallback(
        build_model, lambda m, name: _run_handoff(user_id, messages, m, name, site_hint)
    )


def _run_handoff(
    user_id: Any, messages: list[Message], model: Any, model_name: str, site_hint: str | None
) -> HandoffOut:
    agents = _load()
    box = ToolBox(user_id, RunRecord())
    triage = build_triage(model, box)
    items: list[dict[str, str]] = [
        {"role": m.role, "content": m.content} for m in messages if m.role in ("user", "assistant")
    ]
    if site_hint:
        items.insert(0, {"role": "user", "content": f"(The active site id is {site_hint}.)"})

    async def run(agent: Any, conversation: list[Any]) -> Any:
        return await asyncio.wait_for(
            agents.Runner.run(agent, conversation, max_turns=common.MAX_TURNS),
            timeout=common.AGENT_TIMEOUT_SECONDS,
        )

    async def run_checked() -> Any:
        # First run and the corrective retry share ONE event loop: the model's HTTP client pools
        # connections per loop, and a second asyncio.run() on the same client failed with
        # "Event loop is closed" (surfacing as SSLWantReadError).
        try:
            result = await run(triage, items)
            problem = _check(result, box)
            if problem is not None:
                # One corrective retry: the specialist continues the same conversation with the
                # reason its answer was rejected, and the same checks run on the rewrite.
                feedback = {
                    "role": "user",
                    "content": f"Your answer was rejected: {problem.message} Answer the question "
                    "again: call your tools, use only their numbers, and end with this sentence "
                    "exactly: " + DEMO_DISCLAIMER,
                }
                result = await run(result.last_agent, [*result.to_input_list(), feedback])
                problem = _check(result, box)
            if problem is not None:
                raise problem
            return result
        finally:
            await _close_client(model)

    result = _run_typed(lambda: asyncio.run(run_checked()))
    return HandoffOut(
        answer=str(result.final_output or ""),
        handled_by=result.last_agent.name,
        tools_called=box.record.calls,
        model_used=model_name,
        site_actions=box.record.actions,
    )


async def _close_client(model: Any) -> None:
    """Close the model's HTTP client inside the loop that opened its connections."""
    client = getattr(model, "_client", None)
    close = getattr(client, "close", None)
    if close is not None:
        with contextlib.suppress(Exception):
            await close()


def _run_typed(run: Any) -> Any:
    try:
        return run()
    except TimeoutError as exc:
        raise AgentTimeoutError("The agent run timed out.") from exc
    except AppError:
        raise
    except Exception as exc:  # provider / SDK failure -> typed error, never a bare 500
        raise common.model_error(exc) from exc


def _check(result: Any, box: ToolBox) -> AgentOutputInvalidError | None:
    """None if the answer passes; else the (retryable) reason. Tool failures raise directly."""
    box.record.require_some_success()
    if result.last_agent.name in SPECIALISTS and not box.record.calls:
        return AgentOutputInvalidError(
            f"{result.last_agent.name} answered without calling any tool.",
            details={"check": "tools"},
        )
    try:
        guard_answer(str(result.final_output or ""), box.record, require_numbers_from_tools=False)
    except AgentOutputInvalidError as exc:
        return exc
    return None
