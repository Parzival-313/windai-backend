"""smolagents: a `ToolCallingAgent` explains the SIMULATED anomaly lab
(`POST /api/v1/anomaly-lab/explain`).

Only `ToolCallingAgent` is used. `CodeAgent` (which executes model-written Python) must never be
imported here; a test greps the package for it. The detector's numbers in the response come from the
tool result, never from the model's text.
"""

import concurrent.futures
from typing import Any

from pydantic import BaseModel

from app.agents import common
from app.agents.common import RunRecord, guard_answer, site_args
from app.agents.tools import ToolBox
from app.core.errors import AgentOutputInvalidError, AgentTimeoutError, AppError
from app.schemas.anomaly import AnomalyScenario
from app.schemas.resource import DEMO_DISCLAIMER

MAX_STEPS = 6
RULES = (
    "You explain results of the AEOLUS SIMULATED turbine anomaly lab.\n"
    "- The FIRST sentence of your final answer must say that the data is simulated.\n"
    "- Call simulate_anomalies once for the site and scenario, then explain which hours the "
    "median/MAD detector flagged and what pattern they form. Use only tool outputs for hours, "
    "counts, scores and the threshold.\n"
    "- Optionally call lake_climatology with the site's reference code for context.\n"
    "- If a tool fails, report its error code. Do not guess.\n"
    "- Do not claim a fault diagnosis of any real turbine.\n"
    f"- End with: {DEMO_DISCLAIMER}"
)


class ExplainOut(BaseModel):
    simulated: bool = True
    scenario: str
    flagged_count: int
    flagged_hours: list[int]
    injected_hours: list[int]
    detector: dict[str, Any]
    summary: dict[str, Any]
    explanation: str
    warnings: list[str]
    tools_called: list[dict[str, Any]]
    model_used: str
    disclaimer: str = DEMO_DISCLAIMER


def build_model(name: str | None = None) -> tuple[Any, str]:
    try:
        from smolagents import OpenAIModel
    except ImportError as exc:
        raise common.missing("smolagents", exc) from exc
    key, name = common.model_name_or_first(name)
    # smolagents asks for tool_choice="required"; Groq then answers 400 "Tool choice is required,
    # but model did not call a tool" whenever the model replies in text. With "auto" such a reply
    # becomes a parsing error inside the step loop, which the agent sees and corrects.
    model = OpenAIModel(
        model_id=name,
        api_base=common.GROQ_OPENAI_BASE_URL,
        api_key=key,
        tool_choice="auto",
        # No silent retries: smolagents would wait minutes on a 429 (seen: 167 s, then 458 s);
        # a rate limit is reported at once as 503 CHAT_UNAVAILABLE instead.
        retry=False,
        client_kwargs={"max_retries": 0},
    )
    return model, name


def build_agent(model: Any, box: ToolBox) -> Any:
    try:
        from smolagents import ToolCallingAgent, tool
    except ImportError as exc:
        raise common.missing("smolagents", exc) from exc

    @tool
    def simulate_anomalies(site: str, scenario: str) -> dict:
        """Runs the SIMULATED anomaly lab (injected faults + median/MAD detector) for a site.

        Args:
            site: Name or id of one of the user's sites.
            scenario: One of 'baseline', 'spike', 'drift', 'dropout'.
        """
        return box.call("simulate_anomalies", scenario=scenario, **site_args(site))

    @tool
    def lake_climatology(code: str) -> dict:
        """Returns the climatology (monthly/quarterly wind speed, Weibull) of a reference site.

        Args:
            code: Reference site code such as 'cox_bazar'.
        """
        return box.call("lake_climatology", code=code)

    return ToolCallingAgent(
        tools=[simulate_anomalies, lake_climatology],
        model=model,
        max_steps=MAX_STEPS,
        instructions=RULES,
        add_base_tools=False,
    )


def _first_sentence(text: str) -> str:
    return text.strip().split(".", 1)[0].lower()


def explain(
    user_id: Any, site: str, scenario: AnomalyScenario, model: Any = None, model_name: str = ""
) -> ExplainOut:
    if model is not None:
        return _explain(user_id, site, scenario, model, model_name)
    return common.with_model_fallback(
        build_model, lambda m, name: _explain(user_id, site, scenario, m, name)
    )


def _explain(
    user_id: Any, site: str, scenario: AnomalyScenario, model: Any, model_name: str
) -> ExplainOut:
    box = ToolBox(user_id, RunRecord())
    agent = build_agent(model, box)
    task = f"Explain the anomaly lab result for site '{site}', scenario '{scenario}'."

    raw = _run_typed(lambda: agent.run(task))
    box.record.require_some_success()
    ok = _lab_results(box)
    problem = _check(str(raw), box)
    if problem is not None and ok:
        # One corrective retry in the same memory (reset=False); the same checks run again.
        feedback = (
            f"Your final answer was rejected: {problem.message} Give the final answer again. "
            "Its first sentence must say the data is simulated, use only numbers from the tool "
            f"results, and end with this sentence exactly: {DEMO_DISCLAIMER}"
        )
        raw = _run_typed(lambda: agent.run(feedback, reset=False))
        problem = _check(str(raw), box)
    if problem is not None:
        raise problem
    explanation = str(raw)
    ok = _lab_results(box)
    lab = ok[-1]
    warnings = [f"{c['tool']} failed: {c['error_code']}" for c in box.record.calls if not c["ok"]]
    return ExplainOut(
        scenario=lab["scenario"],
        flagged_count=lab["flagged_count"],
        flagged_hours=lab["flagged_hours"],
        injected_hours=lab["injected_hours"],
        detector=lab["detector"],
        summary=lab["summary"],
        explanation=explanation,
        warnings=warnings,
        tools_called=box.record.calls,
        model_used=model_name,
    )


def _run_typed(run: Any) -> Any:
    # Not `with ThreadPoolExecutor(...)`: its exit waits for the thread, so a run stuck in the
    # model call would hold the request long past the timeout. On timeout the thread is left
    # to finish in the background and the caller gets AGENT_TIMEOUT now.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(run)
    try:
        return future.result(timeout=common.AGENT_TIMEOUT_SECONDS)
    except concurrent.futures.TimeoutError as exc:
        raise AgentTimeoutError("The agent run timed out.") from exc
    except AppError:
        raise
    except Exception as exc:  # provider / framework failure -> typed error, not a bare 500
        raise common.model_error(exc) from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _lab_results(box: ToolBox) -> list[dict[str, Any]]:
    return [r for r in box.record.results if isinstance(r, dict) and r.get("simulated") is True]


def _check(explanation: str, box: ToolBox) -> AgentOutputInvalidError | None:
    """None if the explanation passes every check, else the first failure."""
    if not _lab_results(box):
        return AgentOutputInvalidError("The simulated detector was never run successfully.")
    if "simulated" not in _first_sentence(explanation):
        return AgentOutputInvalidError(
            "The first sentence must say the data is simulated.", details={"check": "simulated"}
        )
    try:
        guard_answer(explanation, box.record, require_numbers_from_tools=True)
    except AgentOutputInvalidError as exc:
        return exc
    return None
