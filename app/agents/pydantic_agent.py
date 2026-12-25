"""PydanticAI: a typed, validated site brief (`POST /api/v1/agents/analyze`).

The model must return a `SiteBrief`. An output validator then checks, in plain Python, that every
number in it equals a number the tools returned (and that the disclaimer is present); on a
mismatch the model is told to retry, and after the retry limit the call fails with
`502 AGENT_OUTPUT_INVALID`. So the typed result cannot contain a number the model made up.
"""

import asyncio
import contextlib
from typing import Any

from pydantic import BaseModel, Field

from app.agents import common
from app.agents.common import RunRecord
from app.agents.common import site_args as ToolBox_site_args
from app.agents.tools import ToolBox
from app.core.errors import AgentOutputInvalidError, AgentTimeoutError, AppError
from app.schemas.resource import DEMO_DISCLAIMER

OUTPUT_RETRIES = 2


class SiteBrief(BaseModel):
    site_name: str
    mean_ws_ms: float = Field(description="Mean wind speed from the resource tool, m/s")
    physics_aep_mwh: float = Field(description="Physics AEP (conservative baseline), MWh/yr")
    physics_cf: float
    ml_aep_mwh: float = Field(description="AI-corrected AEP (upper-range scenario), MWh/yr")
    ml_cf_low: float
    ml_cf_high: float
    extrapolating: bool
    lcoe_physics_bdt_per_mwh: float | None = None
    caveats: list[str] = Field(description="Screening caveats, including extrapolation")
    summary: str = Field(description="Plain-language summary ending with the disclaimer")


class AnalyzeOut(BaseModel):
    brief: SiteBrief
    tools_called: list[dict[str, Any]]
    model_used: str
    disclaimer: str = DEMO_DISCLAIMER


INSTRUCTIONS = (
    "You are the AEOLUS screening analyst. Use the tools to look up the user's site, then "
    "return a SiteBrief. Call estimate_yield for the yield numbers and, when asked about "
    "money, site_finance. Copy numbers from tool results exactly.\n" + common.COMMON_RULES
)


def _expected(record: RunRecord) -> dict[str, Any] | None:
    """Exact values each brief field must have (latest estimate_yield / site_finance result)."""
    ok = [r for r in record.results if isinstance(r, dict)]
    yields = [r for r in ok if "ml" in r and "physics" in r]
    if not yields:
        return None
    y = yields[-1]
    expected: dict[str, Any] = {
        "mean_ws_ms": y["ml"]["mean_ws_ms"],
        "physics_aep_mwh": y["physics"]["physics_aep_mwh"],
        "physics_cf": y["physics"]["physics_cf"],
        "ml_aep_mwh": y["ml"]["corrected_aep_mwh"],
        "ml_cf_low": y["ml"]["range_cf"]["low"],
        "ml_cf_high": y["ml"]["range_cf"]["high"],
        "extrapolating": y["extrapolating"],
    }
    finance = [r for r in ok if "physics" in r and "lcoe_bdt_per_mwh" in r.get("physics", {})]
    expected["lcoe_physics_bdt_per_mwh"] = (
        finance[-1]["physics"]["lcoe_bdt_per_mwh"] if finance else None
    )
    return expected


def validate_brief(brief: SiteBrief, record: RunRecord) -> list[str]:
    """Problems found (empty list = valid). Pure function, tested without any model."""
    expected = _expected(record)
    if expected is None:
        return ["Call estimate_yield first; no yield result is available."]
    problems = []
    for name, want in expected.items():
        got = getattr(brief, name)
        if isinstance(want, bool) or want is None or got is None:
            if got != want:
                problems.append(f"{name}={got} does not match the tool result ({want}).")
        elif not common.approx_in(float(got), {float(want)}, rel=1e-6) and float(got) != float(
            want
        ):
            problems.append(f"{name}={got} does not match the tool result ({want}).")
    if "not bankable" not in brief.summary.lower():
        problems.append(f"The summary must contain: {DEMO_DISCLAIMER}")
    return problems


def build_agent(model: Any) -> Any:
    from pydantic_ai import Agent, ModelRetry, RunContext

    agent: Agent[ToolBox, SiteBrief] = Agent(
        model,
        deps_type=ToolBox,
        output_type=SiteBrief,
        instructions=INSTRUCTIONS,
        retries=OUTPUT_RETRIES,
    )

    @agent.tool
    def list_sites(ctx: RunContext[ToolBox]) -> dict[str, Any]:
        """List the user's saved sites (names and ids)."""
        return ctx.deps.call("list_sites")

    @agent.tool
    def estimate_yield(ctx: RunContext[ToolBox], site: str) -> dict[str, Any]:
        """Physics and AI-corrected yield (AEP MWh, CF) of one site. `site` is its name or id."""
        return ctx.deps.call("estimate_yield", **ToolBox_site_args(site))

    @agent.tool
    def site_resource(ctx: RunContext[ToolBox], site: str) -> dict[str, Any]:
        """Wind resource (Weibull, mean speed) of one site. `site` is its name or id."""
        return ctx.deps.call("site_resource", **ToolBox_site_args(site))

    @agent.tool
    def site_finance(ctx: RunContext[ToolBox], site: str) -> dict[str, Any]:
        """LCOE, NPV and IRR (BDT, illustrative assumptions) of one site."""
        return ctx.deps.call("site_finance", **ToolBox_site_args(site))

    @agent.output_validator
    def check_numbers(ctx: RunContext[ToolBox], brief: SiteBrief) -> SiteBrief:
        problems = validate_brief(brief, ctx.deps.record)
        if problems:
            raise ModelRetry(" ".join(problems))
        return brief

    return agent


def build_model(name: str | None = None) -> tuple[Any, str]:
    """Groq model `name` (default: the first of GROQ_MODELS) for PydanticAI; 503 without a key."""
    try:
        from groq import AsyncGroq
        from pydantic_ai.models.groq import GroqModel
        from pydantic_ai.providers.groq import GroqProvider
    except ImportError as exc:
        raise common.missing("pydantic-ai-slim[groq]", exc) from exc
    key, name = common.model_name_or_first(name)
    # max_retries=0: a 429 moves on to the next model at once (common.with_model_fallback).
    client = AsyncGroq(api_key=key, max_retries=0)
    return GroqModel(name, provider=GroqProvider(groq_client=client)), name


def analyze(user_id: Any, question: str, model: Any = None, model_name: str = "") -> AnalyzeOut:
    if model is not None:
        return _analyze(user_id, question, model, model_name)
    return common.with_model_fallback(
        build_model, lambda m, name: _analyze(user_id, question, m, name)
    )


def _analyze(user_id: Any, question: str, model: Any, model_name: str) -> AnalyzeOut:
    try:
        from pydantic_ai.exceptions import UnexpectedModelBehavior
    except ImportError as exc:
        raise common.missing("pydantic-ai-slim[groq]", exc) from exc
    box = ToolBox(user_id)
    agent = build_agent(model)

    async def run() -> Any:
        try:
            return await asyncio.wait_for(
                agent.run(question, deps=box), timeout=common.AGENT_TIMEOUT_SECONDS
            )
        finally:
            # close this request's client inside the loop that opened its connections
            close = getattr(getattr(model, "client", None), "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()

    try:
        result = asyncio.run(run())
    except TimeoutError as exc:
        raise AgentTimeoutError("The agent run timed out.") from exc
    except UnexpectedModelBehavior as exc:
        box.record.require_some_success()
        raise AgentOutputInvalidError(
            "The model could not produce a brief whose numbers match the tool results.",
            details={"reason": str(exc)[:300]},
        ) from exc
    except AppError:
        raise
    except Exception as exc:  # provider failure (e.g. 429) -> typed error, not a bare 500
        raise common.model_error(exc) from exc
    box.record.require_some_success()
    return AnalyzeOut(brief=result.output, tools_called=box.record.calls, model_used=model_name)
