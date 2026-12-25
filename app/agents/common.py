"""Shared pieces for the agent frameworks: model choice, rules, guards, run records."""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.core.errors import (
    AgentModelError,
    AgentOutputInvalidError,
    AgentsUnavailableError,
    AgentToolFailureError,
)
from app.core.wording import NAMING_RULE
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import chat_service

logger = logging.getLogger(__name__)

AGENT_TIMEOUT_SECONDS = 60
MAX_TURNS = 8

COMMON_RULES = (
    "Rules (no exceptions):\n"
    "- Every number you state must come from a tool result in this conversation. Never estimate, "
    "round differently, or add outside statistics.\n"
    "- If a tool returns an error, say so in plain words and give its error code. Do not "
    "substitute or guess data.\n"
    "- Present the physics yield as the conservative baseline and the AI-corrected yield as an "
    "upper-range scenario. Never call either a prediction, a guarantee or bankable.\n"
    "- If the result says extrapolating is true, warn that the site is outside the AI model's "
    f"training range.\n{NAMING_RULE}- End with this sentence exactly: {DEMO_DISCLAIMER}\n"
    "- If the question is not about wind-energy screening, say that it is out of scope."
)


def require_groq() -> tuple[str, str]:
    """(api key, first configured model). 503 CHAT_UNAVAILABLE when the key is missing."""
    key = chat_service._require_groq_key()  # same check, same error as /chat
    models = chat_service.get_models()
    if not models:
        raise chat_service.ChatUnavailableError("GROQ_MODELS is empty.")
    return key, models[0]


def model_name_or_first(name: str | None) -> tuple[str, str]:
    """(api key, model): `name`, or the first configured model. 503 without a key."""
    key, first = require_groq()
    return key, name or first


def with_model_fallback(build_model: Any, attempt: Any) -> Any:
    """Run `attempt(model, model_name)` on each model of GROQ_MODELS in order, moving on only
    when a model is rate-limited or unavailable (503 CHAT_UNAVAILABLE) or Groq rejected what
    that model generated (a malformed tool call). Any other outcome (an answer, a guard
    rejection, a tool failure, any other bad request) is final. `attempt` must start
    from a fresh tool record, so a failed model's tool calls never reach the answer.
    """
    names: list[str | None] = list(chat_service.get_models()) or [None]
    last: Exception | None = None
    for i, name in enumerate(names):
        model, used = build_model(name)
        try:
            return attempt(model, used)
        except (chat_service.ChatUnavailableError, AgentModelError) as exc:
            if isinstance(exc, AgentModelError) and not getattr(exc, "model_specific", False):
                raise
            last = exc
            if i + 1 < len(names):
                logger.warning(
                    "agent model unavailable; trying next model",
                    extra={"model": used, "next_model": names[i + 1]},
                )
    assert last is not None
    raise last


def missing(package: str, exc: ImportError) -> AgentsUnavailableError:
    return AgentsUnavailableError(
        f"The agent library '{package}' is not installed. Run `uv sync --extra agents`.",
        details={"package": package},
    )


@dataclass
class RunRecord:
    """What the tools did during one run; returned to the caller as `tools_called`."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    results: list[Any] = field(default_factory=list)  # successful tool outputs
    # for the app, never the model: sites the design tools created, delete proposals
    actions: list[dict[str, Any]] = field(default_factory=list)

    def add(self, name: str, ok: bool, error_code: str | None = None, result: Any = None) -> None:
        self.calls.append({"tool": name, "ok": ok, "error_code": error_code})
        if ok:
            self.results.append(result)

    def names(self) -> list[str]:
        return [c["tool"] for c in self.calls]

    def require_some_success(self) -> None:
        if self.calls and not self.results:
            raise AgentToolFailureError(
                "Every tool call failed, so no answer can be given.",
                details={"tools_called": self.calls},
            )


_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Models write minus signs and ranges with typographic dashes: U+2212 minus, en/em dashes,
# figure dash, (non-breaking) hyphens. All are read as "-".
_DASHES = str.maketrans({c: "-" for c in "\u2212\u2010\u2011\u2012\u2013\u2014\ufe63\uff0d"})
# Thousands grouped with a (narrow) no-break or thin space, e.g. "104\u202f083".
_GROUP_SPACE = re.compile(r"(?<=\d)[\u00a0\u202f\u2009](?=\d{3}(?!\d))")


def extract_numbers(text: str) -> list[float]:
    """Numbers stated in free text, with their sign.

    - A dash right before a number is a minus sign ("NPV is -12.8", "\u221212.8", "(\u201312.8)"),
      except after a number or "%" ("15.58%\u201327.96%" is a range, so 27.96 stays positive).
    - Digits glued to a word are part of a name, not a value: "EIA-923", "g36", "gpt-oss-120b".
    """
    text = _GROUP_SPACE.sub("", text.translate(_DASHES))
    out: list[float] = []
    for m in _NUMBER.finditer(text):
        start = m.start()
        prev = text[start - 1] if start else ""
        if prev and (prev.isalnum() or prev in "_."):
            continue
        sign = 1.0
        if prev == "-":
            before = text[: start - 1].rstrip()
            last = before[-1:] if before else ""
            if last and (last.isalpha() or last == "_") and before == text[: start - 1]:
                continue  # "EIA-923": a code, not a negative number
            if not last or not (last.isdigit() or last in "%)"):
                sign = -1.0  # otherwise a range "a - b" or "a%-b": b stays positive
        try:
            out.append(sign * float(m.group().rstrip(",").replace(",", "")))
        except ValueError:
            continue
    return out


def numbers_in(value: Any) -> set[float]:
    """Every number that appears anywhere in a JSON-like value (also inside strings)."""
    found: set[float] = set()

    def walk(v: Any) -> None:
        if isinstance(v, bool):
            return
        if isinstance(v, int | float):
            found.add(round(float(v), 6))
        elif isinstance(v, str):
            for x in extract_numbers(v):
                found.add(round(x, 6))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list | tuple):
            for x in v:
                walk(x)

    walk(value)
    return found


def approx_in(value: float, allowed: set[float], rel: float = 0.005) -> bool:
    return any(abs(value - a) <= max(1e-9, rel * abs(a)) for a in allowed) or value == 0.0


def unsupported_numbers(answer: str, results: list[Any]) -> list[float]:
    """Numbers in the answer that no tool returned (years, list numbers and 1-9 are ignored)."""
    allowed = numbers_in(results)
    bad = []
    for x in extract_numbers(answer):
        if abs(x) < 10 or 1990 <= x <= 2100:
            continue
        if not approx_in(x, allowed):
            bad.append(x)
    return bad


def guard_answer(answer: str, record: RunRecord, *, require_numbers_from_tools: bool) -> None:
    """Deterministic output check (no second LLM). Raises AGENT_OUTPUT_INVALID."""
    if not answer.strip():
        raise AgentOutputInvalidError("The agent returned an empty answer.")
    if record.results and "not bankable" not in answer.lower():
        raise AgentOutputInvalidError(
            "The answer uses tool results but does not carry the disclaimer "
            f"('{DEMO_DISCLAIMER}').",
            details={"check": "disclaimer"},
        )
    if require_numbers_from_tools:
        bad = unsupported_numbers(answer, record.results)
        if bad:
            raise AgentOutputInvalidError(
                "The answer contains numbers that no tool returned.",
                details={"check": "numbers", "unsupported": bad[:10]},
            )


def settings_model_name() -> str:
    return (get_settings().groq_models or [""])[0]


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


GROQ_OPENAI_BASE_URL = "https://api.groq.com/openai/v1"


def site_args(site: str) -> dict[str, str]:
    """One `site` string from the model -> tool kwargs: a UUID is an id, anything else a name."""
    import uuid

    site = (site or "").strip()
    try:
        uuid.UUID(site)
    except ValueError:
        return {"site_name": site}
    return {"site_id": site}


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


# Groq 400s caused by what one model generated (malformed or invented tool calls, text where a
# tool call was required): another model may well succeed, so the fallback tries it.
_MODEL_OUTPUT_FAILURES = (
    "failed to call a function",
    "tool call validation failed",
    "tool choice is required",
)


def _is_network(exc: BaseException) -> bool:
    """A connection-level failure (seen: SSLWantReadError mid-run): worth retrying, not a bug."""
    import ssl

    if isinstance(exc, ConnectionError | ssl.SSLError | TimeoutError):
        return True
    names = [c.__name__ for c in type(exc).__mro__]
    return any(n in ("APIConnectionError", "APITimeoutError", "TransportError") for n in names)


def model_error(exc: BaseException) -> Exception:
    """A provider/framework failure during an agent run -> a typed AppError (never a bare 500).

    Walks the exception chain (frameworks wrap the provider's error): a 429 or 5xx becomes
    503 CHAT_UNAVAILABLE, as does a network failure; anything else 502 AGENT_MODEL_ERROR with
    the provider's message.
    """
    seen: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in seen and len(seen) < 10:
        seen.append(cur)
        cur = cur.__cause__ or cur.__context__
    for e in seen:
        status = _status_of(e)
        if status == 429 or (status is not None and status >= 500) or _is_network(e):
            return chat_service.ChatUnavailableError(
                "The AI model is rate-limited or unavailable right now. Try again in a minute.",
                details={"provider_status": status, "type": type(e).__name__},
            )
    # The first exception that carries a status is the provider's (its message holds the body);
    # below it there is often only a generic transport error.
    provider = next((e for e in seen if _status_of(e) is not None), seen[-1])
    err = AgentModelError(
        "The AI model could not complete the agent run.",
        details={
            "provider_status": _status_of(provider),
            "reason": str(provider)[:300],
            "type": type(provider).__name__,
        },
    )
    err.model_specific = _status_of(provider) == 400 and any(
        m in str(provider).lower() for m in _MODEL_OUTPUT_FAILURES
    )
    return err
