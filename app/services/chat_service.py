"""Site-aware AI chat service using Groq with multi-round tool calling.

Supports both plain-text streaming (`POST /api/v1/chat`) and SSE token streaming
(`POST /api/v1/chat/stream`), keeping model fallback order and owner-scoped tools
backed by existing reusable services (`site_service`, `resource_service`,
`yield_service`, `ml_service`, `turbine_service`).
"""

import asyncio
import inspect
import json
import logging
import math
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from functools import lru_cache
from typing import Any

import groq
import httpx
from sqlalchemy.orm import Session

from app.core.config import DEFAULT_GROQ_MODELS, get_settings
from app.core.errors import AppError
from app.core.wording import NAMING_RULE
from app.db.session import get_sessionmaker
from app.models.site import Site
from app.models.user import User
from app.schemas.chat import ChatIn
from app.schemas.docs import DocSearchHitOut
from app.schemas.ranking import RankMetric
from app.services import (
    assistant_tools,
    chat_agents,
    design_tools,
    ml_service,
    rag_service,
    ranking_service,
    resource_service,
    site_service,
    turbine_service,
    what_if_service,
    yield_service,
)

logger = logging.getLogger(__name__)

# Default Groq models (overridable via GROQ_MODELS env var). First = preferred.
MODELS = list(DEFAULT_GROQ_MODELS)
# Only reasoning models confirmed to accept reasoning_effort / include_reasoning with these values.
REASONING_MODELS = {"openai/gpt-oss-120b"}
# Status codes worth skipping to the next model: missing/retired model, rate limit, server error.
# 413: the request is over THIS model's token-per-minute limit (Groq free tier); another
# model has its own limit, so try the next one.
RETRY_STATUS = {404, 413, 429, 498, 500, 502, 503}

ALL_MODELS_FAILED_MESSAGE = "All AI models are unavailable right now. Try again in a minute."
INTERRUPTED_TEXT_NOTICE = "\n\n[Response interrupted before completion. Please try again.]"

MAX_TOOL_ROUNDS = 4
# When every model is rate limited, the stream waits (and tells the app) up to this long in total.
MAX_RATE_LIMIT_WAIT_SECONDS = 30.0

SYSTEM_PROMPT = (
    "You are the assistant inside AEOLUS, a screening-level wind resource and energy "
    "assessment tool for Bangladesh. Help the user with wind energy, turbines, site "
    "selection, and using the app. Be concise.\n"
    "You have tools (`list_sites`, `get_resource`, `get_yield`, `get_yield_ml`, "
    "`list_turbine_classes`, `rank_bd_sites`, `simulate_what_if`) to inspect the user's "
    "saved sites, wind resource, physics yield, AI-corrected yield, turbine classes, "
    "Bangladesh reference site rankings, and non-mutating what-if turbine count scenarios. "
    "Always call the relevant tools instead of inventing project numbers.\n"
    "You also have site-design tools (`suggest_site_locations`, `suggest_site_changes`, "
    "`create_best_site`, `create_site`, `create_site_variant`, `merge_sites`, "
    "`propose_delete_site`) to suggest and create sites.\n"
    "When reporting energy yield or AI results:\n"
    "- Always state that the physics output is the lower, conservative screening estimate.\n"
    "- Always state that the AI-corrected output is an upper-range scenario learned from a "
    "small 30-site US demo dataset, not a prediction or guarantee.\n"
    "- Always state that results are demo screening data, not bankable (never bankable).\n"
    "- Whenever `extrapolating` is true, explicitly flag and warn the user that the site's "
    "wind speed is outside the US training range (extrapolating).\n"
    + NAMING_RULE
    + design_tools.RULES
    + "\n"
    + assistant_tools.RULES
)

CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_sites",
            "description": "List all wind sites owned by the current user.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_resource",
            "description": (
                "Get nearest-reference wind resource data (Weibull A/k, mean wind speed, "
                "dominant direction, quarterly wind speeds, air density) for an owned site."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "site_id": {
                        "type": "string",
                        "description": "UUID of the user's site.",
                    }
                },
                "required": ["site_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_yield",
            "description": (
                "Get the conservative physics-only screening AEP (MWh/yr) and capacity factor "
                "for an owned site."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "site_id": {
                        "type": "string",
                        "description": "UUID of the user's site.",
                    }
                },
                "required": ["site_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_yield_ml",
            "description": (
                "Get both conservative physics yield and the AI-corrected upper-range scenario "
                "(including range_cf, extrapolating flag, and caveats) for an owned site."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "site_id": {
                        "type": "string",
                        "description": "UUID of the user's site.",
                    }
                },
                "required": ["site_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_turbine_classes",
            "description": (
                "List available turbine classes (g36, g45, g62) with rated kW, rotor diameter, "
                "hub height, and cut-in/rated/cut-out wind speeds."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rank_bd_sites",
            "description": (
                "Rank all 10 Bangladesh screening reference sites by physics_cf, corrected_cf, "
                "mean_ws_ms, physics_aep_mwh, or corrected_aep_mwh under a turbine class "
                "(defaults to physics_cf and g36)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sort_by": {
                        "type": "string",
                        "enum": [
                            "physics_cf",
                            "corrected_cf",
                            "mean_ws_ms",
                            "physics_aep_mwh",
                            "corrected_aep_mwh",
                        ],
                        "description": "Metric to rank Bangladesh sites by (descending).",
                    },
                    "turbine_class_id": {
                        "type": "string",
                        "description": "Turbine class id to evaluate (e.g. g36, g45, g62).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_what_if",
            "description": (
                "Simulate a hypothetical turbine count (1-80) and optional turbine_class_id "
                "override for an owned site without modifying the saved site layout."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "site_id": {
                        "type": "string",
                        "description": "UUID of the user's site.",
                    },
                    "count": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 80,
                        "description": "Hypothetical number of turbines (1-80).",
                    },
                    "turbine_class_id": {
                        "type": "string",
                        "description": (
                            "Optional turbine class id override "
                            "(defaults to the site's saved class)."
                        ),
                    },
                },
                "required": ["site_id", "count"],
            },
        },
    },
]

CHAT_TOOLS += design_tools.TOOLS + assistant_tools.TOOLS


class ChatUnavailableError(AppError):
    status_code = 503
    code = "CHAT_UNAVAILABLE"


class _RetryableStreamError(Exception):
    """Internal signal for a retryable provider error seen in an SSE chunk before answer text."""


def get_models() -> list[str]:
    """Return configured Groq model IDs in fallback order."""
    return list(get_settings().groq_models)


def _error_detail_text(exc: groq.APIStatusError) -> str:
    """Extract lowercase error code/message text from a Groq APIStatusError."""
    parts: list[str] = []
    if exc.message:
        parts.append(str(exc.message))
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            for key in ("code", "message", "type"):
                val = err.get(key)
                if val:
                    parts.append(str(val))
        for key in ("code", "message"):
            val = body.get(key)
            if val:
                parts.append(str(val))
    parts.append(str(exc))
    return " ".join(parts).lower()


_MALFORMED_TOOL_CALL = (
    "model called a tool",
    "tool call validation failed",
    "failed to call a function",
    "tool_use_failed",
)


def is_malformed_tool_call(exc: Exception) -> bool:
    """The model produced an invalid tool call (e.g. a tool name that does not exist). That is
    this model's fault, so another model may well succeed with the same request."""
    if not isinstance(exc, groq.APIError):
        return False
    text = _error_detail_text(exc) if isinstance(exc, groq.APIStatusError) else str(exc).lower()
    return any(needle in text for needle in _MALFORMED_TOOL_CALL)


def is_retryable_model_error(exc: Exception) -> bool:
    """True when the error should skip to the next Groq model instead of failing the request."""
    if isinstance(
        exc,
        (
            _RetryableStreamError,
            groq.APITimeoutError,
            groq.APIConnectionError,
            TimeoutError,
            httpx.TimeoutException,
        ),
    ):
        return True
    if isinstance(exc, groq.APIStatusError):
        if exc.status_code in RETRY_STATUS:
            return True
        if exc.status_code == 400:
            detail = _error_detail_text(exc)
            if any(
                needle in detail
                for needle in ("model_decommissioned", "model_not_found", "decommissioned")
            ):
                return True
            if "model" in detail and ("not found" in detail or "does not exist" in detail):
                return True
    return False


def _require_groq_key() -> str:
    # Checked on first use, so the API still starts when GROQ_API_KEY is missing.
    key = get_settings().groq_api_key
    if key is None:
        raise ChatUnavailableError("Chat is not configured (GROQ_API_KEY is empty).")
    return key.get_secret_value()


@lru_cache
def get_client() -> groq.Groq:
    return groq.Groq(api_key=_require_groq_key(), max_retries=0)


@lru_cache
def get_async_client() -> groq.AsyncGroq:
    return groq.AsyncGroq(api_key=_require_groq_key(), max_retries=0)


def _latest_user_query(body: ChatIn) -> str:
    for msg in reversed(body.messages):
        if msg.role == "user" and msg.content.strip():
            return msg.content
    return ""


def build_messages(
    body: ChatIn,
    *,
    active_site: Site | None = None,
    rag_chunks: Sequence[DocSearchHitOut] | None = None,
    system_prompt: str = SYSTEM_PROMPT,
) -> list[dict[str, Any]]:
    """Build the initial system + conversation messages list for Groq."""
    parts = [system_prompt]
    if active_site is not None:
        lat, lon = site_service.point_lat_lon(active_site.center)
        parts.append(
            f"Active site context: name='{active_site.name}', site_id='{active_site.id}', "
            f"lat={lat:.4f}, lon={lon:.4f}, turbine_class_id='{active_site.turbine_class_id}', "
            f"n_turbines_placed={len(active_site.turbines)}. "
            "If the user refers to 'this site' or asks about their current site, use this site_id."
        )
    dash = getattr(body, "dashboard", None)
    if dash is not None:
        shown = {k: v for k, v in dash.model_dump().items() if v is not None}
        if shown:
            parts.append("Dashboard now: " + ", ".join(f"{k}={v}" for k, v in shown.items()) + ".")
    if rag_chunks:
        formatted = "\n\n".join(
            f"[{idx}] Source: {hit.source}\n{hit.content}"
            for idx, hit in enumerate(rag_chunks, start=1)
        )
        parts.append(
            "Relevant AEOLUS documentation (cite source filenames when answering methodology, "
            f"site, or data-caveat questions):\n{formatted}"
        )
    return [
        {"role": "system", "content": "\n\n".join(parts)},
        *({"role": m.role, "content": m.content} for m in body.messages),
    ]


def _parse_arguments(raw_arguments: str | dict[str, Any] | None) -> dict[str, Any]:
    if raw_arguments is None or raw_arguments == "":
        return {}
    if isinstance(raw_arguments, dict):
        return raw_arguments
    if not isinstance(raw_arguments, str):
        raise ValueError("Tool arguments must be a JSON object.")
    parsed = json.loads(raw_arguments)
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("Tool arguments must decode to a JSON object.")
    return parsed


def _resolve_site_id(
    args: dict[str, Any],
    *,
    default_site_id: uuid.UUID | None,
) -> tuple[uuid.UUID | None, dict[str, Any] | None]:
    raw_site_id = args.get("site_id")
    if raw_site_id in (None, ""):
        if default_site_id is not None:
            return default_site_id, None
        return None, {
            "error": "MISSING_SITE_ID",
            "message": "site_id is required; call list_sites first to find an owned site_id.",
        }
    try:
        return uuid.UUID(str(raw_site_id)), None
    except ValueError:
        return None, {
            "error": "INVALID_SITE_ID",
            "message": f"Invalid site_id '{raw_site_id}'. Expected a UUID.",
        }


def execute_tool(
    db: Session,
    owner: User,
    name: str,
    raw_arguments: str | dict[str, Any] | None,
    *,
    default_site_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Execute one owner-scoped chat tool call and return a JSON-serializable dict."""
    try:
        args = _parse_arguments(raw_arguments)
    except (json.JSONDecodeError, ValueError) as exc:
        return {"error": "INVALID_ARGUMENTS", "message": f"Invalid tool arguments: {exc}"}

    try:
        if name == "list_sites":
            sites = site_service.list_sites(db, owner)
            summaries = []
            for site in sites:
                lat, lon = site_service.point_lat_lon(site.center)
                summaries.append(
                    {
                        "site_id": str(site.id),
                        "name": site.name,
                        "lat": lat,
                        "lon": lon,
                        "radius_m": site.radius_m,
                        "turbine_count_requested": site.turbine_count,
                        "n_turbines_placed": len(site.turbines),
                        "turbine_class_id": site.turbine_class_id,
                        "layout_dir_deg": site.layout_dir_deg,
                    }
                )
            return {"count": len(summaries), "sites": summaries}

        if name == "list_turbine_classes":
            classes = turbine_service.list_classes(db)
            return {
                "count": len(classes),
                "turbine_classes": [
                    {
                        "id": cls.id,
                        "name": cls.name,
                        "rated_kw": cls.rated_kw,
                        "rotor_d_m": cls.rotor_d_m,
                        "hub_h_m": cls.hub_h_m,
                        "v_in_ms": cls.v_in,
                        "v_rated_ms": cls.v_rated,
                        "v_out_ms": cls.v_out,
                        "rpm_min": cls.rpm_min,
                        "rpm_max": cls.rpm_max,
                    }
                    for cls in classes
                ],
            }

        if name == "rank_bd_sites":
            raw_sort = args.get("sort_by")
            if raw_sort in (None, ""):
                sort_by: RankMetric = ranking_service.DEFAULT_SORT_BY
            elif isinstance(raw_sort, str) and raw_sort in ranking_service.VALID_RANK_METRICS:
                sort_by = raw_sort  # type: ignore[assignment]
            else:
                return {
                    "error": "INVALID_ARGUMENTS",
                    "message": (
                        "sort_by must be one of: "
                        + ", ".join(sorted(ranking_service.VALID_RANK_METRICS))
                    ),
                }
            raw_cls = args.get("turbine_class_id")
            turbine_class_id = (
                ranking_service.DEFAULT_TURBINE_CLASS_ID if raw_cls in (None, "") else str(raw_cls)
            )
            return ranking_service.rank_bangladesh_sites(
                db, sort_by=sort_by, turbine_class_id=turbine_class_id
            ).model_dump(mode="json")

        if name == "simulate_what_if":
            site_uuid, err = _resolve_site_id(args, default_site_id=default_site_id)
            if err is not None:
                return err
            assert site_uuid is not None
            raw_count = args.get("count")
            if not isinstance(raw_count, int) or isinstance(raw_count, bool):
                return {
                    "error": "INVALID_ARGUMENTS",
                    "message": "count must be an integer between 1 and 80.",
                }
            raw_cls = args.get("turbine_class_id")
            turbine_class_id = None if raw_cls in (None, "") else str(raw_cls)
            return what_if_service.simulate_site_what_if(
                db,
                owner,
                site_uuid,
                count=raw_count,
                turbine_class_id=turbine_class_id,
            ).model_dump(mode="json")

        if name in {"get_resource", "get_yield", "get_yield_ml"}:
            site_uuid, err = _resolve_site_id(args, default_site_id=default_site_id)
            if err is not None:
                return err
            assert site_uuid is not None
            if name == "get_resource":
                return resource_service.get_site_resource(db, owner, site_uuid).model_dump(
                    mode="json"
                )
            if name == "get_yield":
                return yield_service.get_site_yield(db, owner, site_uuid).model_dump(mode="json")
            return ml_service.get_site_yield_ml(db, owner, site_uuid).model_dump(mode="json")

        if name in design_tools.NAMES:
            return design_tools.execute(db, owner, name, args, default_site_id=default_site_id)
        if name in assistant_tools.NAMES:
            return assistant_tools.execute(db, owner, name, args, default_site_id=default_site_id)

        return {"error": "UNKNOWN_TOOL", "message": f"Unknown tool '{name}'."}
    except AppError as exc:
        return {"error": exc.code, "message": exc.message}


def execute_tool_in_new_session(
    owner: User,
    name: str,
    raw_arguments: str | dict[str, Any] | None,
    *,
    default_site_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Open a short-lived DB session per tool call (never hold request DbSession across streams)."""
    with get_sessionmaker()() as db:
        return execute_tool(db, owner, name, raw_arguments, default_site_id=default_site_id)


def delta_text(chunk: Any) -> str:
    """The new text in one stream chunk ("" for role-only or final chunks)."""
    if not chunk.choices:
        return ""
    return chunk.choices[0].delta.content or ""


def sse_event(event_type: str, text: str) -> str:
    return f"data: {json.dumps({'type': event_type, 'text': text})}\n\n"


def app_event(event_type: str, action: dict[str, Any]) -> str:
    """A frame for the app only: `site_action` (a created site or a delete proposal to
    apply) or `ui_action` (a dashboard change the browser carries out)."""
    return f"data: {json.dumps({'type': event_type, 'action': action})}\n\n"


def agent_event(event: str, **data: Any) -> str:
    """A progress frame for the app: which agent is chosen, working, or waiting."""
    return f"data: {json.dumps({'type': 'agent', 'event': event, **data})}\n\n"


def _retry_after_seconds(exc: Exception) -> float | None:
    """Groq's `retry-after` on a 429, so a short per-minute limit can be waited out."""
    if getattr(exc, "status_code", None) != 429:
        return None
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        seconds = float(headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def chunk_events(chunk: Any) -> Iterator[str]:
    if chunk.choices:
        delta = chunk.choices[0].delta
        reasoning = getattr(delta, "reasoning", None)
        if reasoning:
            yield sse_event("thinking", reasoning)
        content = getattr(delta, "content", None)
        if content:
            yield sse_event("token", content)
    x_groq = getattr(chunk, "x_groq", None)
    x_error = getattr(x_groq, "error", None) if x_groq is not None else None
    if x_error:
        yield sse_event("error", x_error)


async def close_stream(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        res = close()
        if inspect.isawaitable(res):
            await res


def _close_sync_stream(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        close()


def stream_error_text(exc: Exception) -> str:
    if isinstance(exc, groq.APIStatusError):
        return f"Groq error {exc.status_code}: {exc.message}"
    if isinstance(exc, (groq.APITimeoutError, TimeoutError, httpx.TimeoutException)):
        return "AI provider timed out."
    if isinstance(exc, groq.APIConnectionError):
        return "Connection to AI provider lost."
    if isinstance(exc, ChatUnavailableError):
        return exc.message
    return "An unexpected error occurred while streaming."


def _accumulate_chunk(
    chunk: Any,
    content_parts: list[str],
    pending_tool_calls: dict[int, dict[str, str]],
) -> None:
    if not getattr(chunk, "choices", None):
        return
    delta = chunk.choices[0].delta
    content = getattr(delta, "content", None)
    if content:
        content_parts.append(content)
    tool_calls = getattr(delta, "tool_calls", None)
    if not tool_calls:
        return
    for tc in tool_calls:
        raw_idx = getattr(tc, "index", None)
        idx = raw_idx if isinstance(raw_idx, int) else 0
        entry = pending_tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        tc_id = getattr(tc, "id", None)
        if tc_id:
            entry["id"] = tc_id
        fn = getattr(tc, "function", None)
        if fn is not None:
            fn_name = getattr(fn, "name", None)
            if fn_name:
                entry["name"] += fn_name
            fn_args = getattr(fn, "arguments", None)
            if fn_args:
                entry["arguments"] += fn_args


TOOL_ERROR_HINT = (
    "This call gave no data. Correct the arguments and call again, or tell the user what went "
    "wrong. Do not give places, figures or coordinates from memory."
)


def _build_tool_messages(
    content_parts: list[str],
    pending_tool_calls: dict[int, dict[str, str]],
    tool_results: list[tuple[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    assistant_tool_calls = [
        {
            "id": entry["id"] or f"call_{idx}",
            "type": "function",
            "function": {
                "name": entry["name"],
                "arguments": entry["arguments"] or "{}",
            },
        }
        for idx, entry in sorted(pending_tool_calls.items())
    ]
    assistant_msg: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts) or None,
        "tool_calls": assistant_tool_calls,
    }
    tool_msgs = [
        {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(
                {**result, "instruction": TOOL_ERROR_HINT} if "error" in result else result
            ),
        }
        for call_id, result in tool_results
    ]
    return [assistant_msg, *tool_msgs]


def _completion_kwargs(
    model: str,
    messages: list[dict[str, Any]],
    *,
    allow_tools: bool,
    include_reasoning_params: bool,
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "temperature": 0.2,  # answers report tool results: precise beats creative
    }
    tools = CHAT_TOOLS if tools is None else tools
    if allow_tools and tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    if include_reasoning_params and model in REASONING_MODELS:
        kwargs["reasoning_effort"] = "low"
        kwargs["include_reasoning"] = True
    return kwargs


def _resolve_active_site(db: Session, user: User, site_id: uuid.UUID | None) -> Site | None:
    if site_id is None:
        return None
    return site_service.get_site(db, user, site_id)


def _open_sync_stream(
    client: groq.Groq,
    messages: list[dict[str, Any]],
    *,
    models: Sequence[str],
    start_model_idx: int,
    failed_models: set[str],
    allow_tools: bool,
) -> tuple[int, Any, Iterator[Any]]:
    for idx in range(start_model_idx, len(models)):
        model = models[idx]
        if model in failed_models:
            continue
        kwargs = _completion_kwargs(
            model,
            messages,
            allow_tools=allow_tools,
            include_reasoning_params=False,
        )
        raw_stream = None
        try:
            raw_stream = client.chat.completions.create(**kwargs)
            stream = iter(raw_stream)
            first = next(stream, None)
            return idx, first, stream
        except Exception as exc:
            _close_sync_stream(raw_stream)
            if is_retryable_model_error(exc):
                failed_models.add(model)
                logger.warning(
                    "Groq model skipped",
                    extra={
                        "model": model,
                        "status_code": getattr(exc, "status_code", None),
                        "error_type": type(exc).__name__,
                    },
                )
                continue
            if isinstance(exc, groq.APIStatusError):
                raise ChatUnavailableError(
                    f"Groq error {exc.status_code}: {exc.message}", status_code=502
                ) from exc
            raise
    raise ChatUnavailableError(ALL_MODELS_FAILED_MESSAGE)


async def _open_async_stream(
    client: groq.AsyncGroq,
    messages: list[dict[str, Any]],
    *,
    models: Sequence[str],
    start_model_idx: int,
    failed_models: set[str],
    allow_tools: bool,
    tools: list[dict[str, Any]],
    retry_after: dict[str, float],
) -> tuple[int, Any, AsyncIterator[Any], Any]:
    for idx in range(start_model_idx, len(models)):
        model = models[idx]
        if model in failed_models:
            continue
        kwargs = _completion_kwargs(
            model,
            messages,
            allow_tools=allow_tools,
            include_reasoning_params=True,
            tools=tools,
        )
        raw_stream = None
        try:
            raw_stream = await client.chat.completions.create(**kwargs)
            stream = aiter(raw_stream)
            first = await anext(stream, None)
            return idx, first, stream, raw_stream
        except Exception as exc:
            await close_stream(raw_stream)
            if is_retryable_model_error(exc) or is_malformed_tool_call(exc):
                failed_models.add(model)
                wait = _retry_after_seconds(exc)
                if wait is not None:
                    retry_after[model] = wait
                logger.warning(
                    "Groq model skipped",
                    extra={
                        "model": model,
                        "status_code": getattr(exc, "status_code", None),
                        "error_type": type(exc).__name__,
                    },
                )
                continue
            if isinstance(exc, groq.APIStatusError):
                raise ChatUnavailableError(
                    f"Groq error {exc.status_code}: {exc.message}", status_code=502
                ) from exc
            raise
    raise ChatUnavailableError(ALL_MODELS_FAILED_MESSAGE)


def open_chat_text_stream(
    db: Session,
    user: User,
    body: ChatIn,
    *,
    client: groq.Groq | None = None,
) -> Iterator[str]:
    """Validate context, open round-0 Groq stream, and yield text chunks across tool rounds."""
    active_site = _resolve_active_site(db, user, body.site_id)
    groq_client = client if client is not None else get_client()
    rag_chunks = rag_service.retrieve_chat_context(
        db, _latest_user_query(body), limit=rag_service.DEFAULT_TOP_K
    )
    messages = build_messages(body, active_site=active_site, rag_chunks=rag_chunks)
    default_site_id = active_site.id if active_site is not None else None

    models = get_models()
    failed_models: set[str] = set()
    model_idx, first, stream = _open_sync_stream(
        groq_client,
        messages,
        models=models,
        start_model_idx=0,
        failed_models=failed_models,
        allow_tools=True,
    )

    def gen() -> Iterator[str]:
        current_model_idx = model_idx
        current_first = first
        current_stream = stream
        rounds_executed = 0
        answer_started = False

        while True:
            content_parts: list[str] = []
            pending_tool_calls: dict[int, dict[str, str]] = {}
            allow_tools = rounds_executed < MAX_TOOL_ROUNDS
            try:
                if current_first is not None:
                    text = delta_text(current_first)
                    if text:
                        answer_started = True
                        yield text
                    _accumulate_chunk(current_first, content_parts, pending_tool_calls)
                for chunk in current_stream:
                    text = delta_text(chunk)
                    if text:
                        answer_started = True
                        yield text
                    _accumulate_chunk(chunk, content_parts, pending_tool_calls)
            except Exception as exc:
                if not answer_started and is_retryable_model_error(exc):
                    _close_sync_stream(current_stream)
                    current_stream = None
                    failed_model = models[current_model_idx]
                    failed_models.add(failed_model)
                    logger.warning(
                        "Groq model failed before answer text; trying next model",
                        extra={
                            "model": failed_model,
                            "status_code": getattr(exc, "status_code", None),
                            "error_type": type(exc).__name__,
                        },
                    )
                    try:
                        current_model_idx, current_first, current_stream = _open_sync_stream(
                            groq_client,
                            messages,
                            models=models,
                            start_model_idx=current_model_idx,
                            failed_models=failed_models,
                            allow_tools=allow_tools,
                        )
                    except Exception as fallback_exc:
                        logger.warning(
                            "chat fallback failed",
                            extra={"error_type": type(fallback_exc).__name__},
                        )
                        yield stream_error_text(fallback_exc)
                        return
                    continue
                logger.warning(
                    "chat stream interrupted",
                    extra={
                        "model": models[current_model_idx],
                        "error_type": type(exc).__name__,
                        "answer_started": answer_started,
                    },
                )
                yield INTERRUPTED_TEXT_NOTICE if answer_started else stream_error_text(exc)
                return
            finally:
                _close_sync_stream(current_stream)

            if not pending_tool_calls or rounds_executed >= MAX_TOOL_ROUNDS:
                logger.info(
                    "chat answered",
                    extra={"model": models[current_model_idx], "endpoint": "chat"},
                )
                break

            tool_results: list[tuple[str, dict[str, Any]]] = []
            for idx, tc in sorted(pending_tool_calls.items()):
                call_id = tc["id"] or f"call_{idx}"
                result = execute_tool_in_new_session(
                    user,
                    tc["name"],
                    tc["arguments"],
                    default_site_id=default_site_id,
                )
                model_view, _events = assistant_tools.app_events(result)
                tool_results.append((call_id, model_view))

            messages.extend(_build_tool_messages(content_parts, pending_tool_calls, tool_results))
            rounds_executed += 1
            allow_tools = rounds_executed < MAX_TOOL_ROUNDS
            try:
                current_model_idx, current_first, current_stream = _open_sync_stream(
                    groq_client,
                    messages,
                    models=models,
                    start_model_idx=current_model_idx,
                    failed_models=failed_models,
                    allow_tools=allow_tools,
                )
            except Exception as exc:
                logger.warning(
                    "chat round fallback failed",
                    extra={"error_type": type(exc).__name__, "answer_started": answer_started},
                )
                yield INTERRUPTED_TEXT_NOTICE if answer_started else stream_error_text(exc)
                return

    return gen()


def _sse_chunk_events(
    chunk: Any,
    content_parts: list[str],
    pending_tool_calls: dict[int, dict[str, str]],
    answer_started: bool,
) -> tuple[list[str], bool]:
    """Validate SSE chunk before answer text, emit events, accumulate state, and update flag."""
    x_groq = getattr(chunk, "x_groq", None)
    x_error = getattr(x_groq, "error", None) if x_groq is not None else None
    if x_error and not answer_started:
        raise _RetryableStreamError(str(x_error))
    if getattr(chunk, "choices", None) and getattr(chunk.choices[0].delta, "content", None):
        answer_started = True
    events = list(chunk_events(chunk))
    _accumulate_chunk(chunk, content_parts, pending_tool_calls)
    return events, answer_started


def _docs_context(query: str) -> list[DocSearchHitOut]:
    with get_sessionmaker()() as db:
        return list(rag_service.retrieve_chat_context(db, query, limit=rag_service.DEFAULT_TOP_K))


async def open_chat_sse_stream(
    db: Session,
    user: User,
    body: ChatIn,
    *,
    client: groq.AsyncGroq | None = None,
) -> AsyncIterator[str]:
    """Check the request, then stream: route to specialists, run their tools, write the answer.

    A bad site id or a missing key still fails with a normal HTTP error. Everything after that
    happens inside the stream, so the app can show each step while it runs.
    """
    active_site = _resolve_active_site(db, user, body.site_id)
    groq_client = client if client is not None else get_async_client()
    default_site_id = active_site.id if active_site is not None else None
    models = get_models()
    # Built now: the request's DB session may be closed once streaming starts.
    context = build_messages(body, active_site=active_site, system_prompt="")[0]["content"].strip()

    async def gen() -> AsyncIterator[str]:
        failed_models: set[str] = set()
        retry_after: dict[str, float] = {}
        model_idx = 0
        current_raw: Any = None
        rounds_executed = 0
        waited = 0.0
        step = 0
        disconnected = False
        answer_started = False
        site_changed = False

        try:
            yield agent_event("routing")
            history = chat_agents.recent_messages(body.messages)
            plan = await chat_agents.route(groq_client, models, history)
            yield agent_event(
                "plan",
                agents=[{"id": a.id, "label": a.label} for a in plan.agents],
                routed_by=plan.routed_by,
            )

            rag_chunks: list[DocSearchHitOut] = []
            if plan.uses_docs:
                step += 1
                yield agent_event(
                    "step_start", id=step, agent="docs", label="Searching the documentation"
                )
                rag_chunks = await asyncio.to_thread(_docs_context, _latest_user_query(body))
                yield agent_event("step_end", id=step, ok=bool(rag_chunks))

            messages = build_messages(
                body.model_copy(update={"messages": history, "dashboard": None}),
                rag_chunks=rag_chunks,
                system_prompt="\n\n".join(
                    part for part in (chat_agents.system_prompt(plan), context) if part
                ),
            )
            names = set(plan.tool_names)
            tools = [t for t in CHAT_TOOLS if t["function"]["name"] in names]

            while True:
                content_parts: list[str] = []
                pending_tool_calls: dict[int, dict[str, str]] = {}
                try:
                    model_idx, first, stream, current_raw = await _open_async_stream(
                        groq_client,
                        messages,
                        models=models,
                        start_model_idx=model_idx,
                        failed_models=failed_models,
                        allow_tools=rounds_executed < plan.max_rounds,
                        tools=tools,
                        retry_after=retry_after,
                    )
                except ChatUnavailableError:
                    wait = min(retry_after.values(), default=None)
                    if wait is None or waited + wait > MAX_RATE_LIMIT_WAIT_SECONDS:
                        raise
                    wait += 0.5  # the limit resets just after the advertised time
                    waited += wait
                    yield agent_event("waiting", seconds=math.ceil(wait))
                    await asyncio.sleep(wait)
                    failed_models -= set(retry_after)
                    retry_after.clear()
                    model_idx = 0
                    continue

                try:
                    if first is not None:
                        events, answer_started = _sse_chunk_events(
                            first, content_parts, pending_tool_calls, answer_started
                        )
                        for event in events:
                            yield event
                    async for chunk in stream:
                        events, answer_started = _sse_chunk_events(
                            chunk, content_parts, pending_tool_calls, answer_started
                        )
                        for event in events:
                            yield event
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    bad_tool_call = is_malformed_tool_call(exc)
                    if not bad_tool_call and (answer_started or not is_retryable_model_error(exc)):
                        raise
                    if bad_tool_call and answer_started:
                        # the next model continues the answer in a new paragraph
                        yield sse_event("token", "\n\n")
                    failed_models.add(models[model_idx])
                    logger.warning(
                        "Groq SSE model failed before answer text; trying next model",
                        extra={
                            "model": models[model_idx],
                            "status_code": getattr(exc, "status_code", None),
                            "error_type": type(exc).__name__,
                        },
                    )
                    continue
                finally:
                    await close_stream(current_raw)
                    current_raw = None

                if not pending_tool_calls or rounds_executed >= plan.max_rounds:
                    logger.info(
                        "chat answered",
                        extra={
                            "model": models[model_idx],
                            "endpoint": "chat/stream",
                            "agents": [a.id for a in plan.agents],
                            "routed_by": plan.routed_by,
                        },
                    )
                    break

                tool_results: list[tuple[str, dict[str, Any]]] = []
                for idx, tc in sorted(pending_tool_calls.items()):
                    step += 1
                    yield agent_event(
                        "step_start",
                        id=step,
                        agent=plan.owner_of(tc["name"]).id,
                        label=chat_agents.TOOL_LABELS.get(tc["name"], "Working"),
                    )
                    result = await asyncio.to_thread(
                        execute_tool_in_new_session,
                        user,
                        tc["name"],
                        design_tools.keep_place(
                            tc["name"], tc["arguments"], _latest_user_query(body)
                        ),
                        default_site_id=default_site_id,
                    )
                    yield agent_event("step_end", id=step, ok="error" not in result)
                    model_view, app_frames = assistant_tools.app_events(result)
                    tool_results.append((tc["id"] or f"call_{idx}", model_view))
                    for event_type, payload in app_frames:
                        # for the app only (refresh the map, show an Apply card, switch views)
                        site_changed = site_changed or payload.get("type") == "site_created"
                        yield app_event(event_type, payload)

                messages.extend(
                    _build_tool_messages(content_parts, pending_tool_calls, tool_results)
                )
                rounds_executed += 1
        except asyncio.CancelledError:
            disconnected = True
            raise
        except Exception as exc:
            logger.warning(
                "chat SSE stream failed",
                extra={
                    "model": models[model_idx] if model_idx < len(models) else None,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:300],
                    "answer_started": answer_started,
                },
            )
            detail = stream_error_text(exc)
            msg = f"Response interrupted before completion: {detail}" if answer_started else detail
            if site_changed:
                msg += " Your new site was already saved, so there is no need to ask again."
            yield sse_event("error", msg)
        finally:
            await close_stream(current_raw)

        if not disconnected:
            yield "data: [DONE]\n\n"

    return gen()
