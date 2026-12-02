"""`/api/v1/chat` — AI assistant (Groq), streamed as plain text or SSE.

Login required. No history is stored: the client sends the whole conversation each time.
Tries the models in `MODELS` in order and skips one that is busy or out of quota.
In Go terms: Groq's SDK is an OpenAI-style HTTP client; we just range over its stream.
"""

import asyncio
import inspect
import json
import logging
from collections.abc import AsyncIterator, Iterator
from functools import lru_cache
from typing import Any, Literal

import groq
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.rate_limit import chat_limit, limiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])

# Groq production models (console.groq.com/docs/models, 2026-12-01). First = preferred.
MODELS = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
# Only reasoning models accept reasoning_effort / include_reasoning (non-reasoning models 400).
REASONING_MODELS = {"openai/gpt-oss-120b"}

# Status codes worth trying the next model for: rate limit / quota, overloaded, server error.
RETRY_STATUS = {429, 498, 500, 502, 503}

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}

SYSTEM_PROMPT = (
    "You are the assistant inside AEOLUS, a screening-level wind resource and energy "
    "assessment tool for Bangladesh. Help the user with wind energy, turbines, site "
    "selection and using the app. Be concise. You do not have access to the user's "
    "project data yet: if asked for specific results, say so instead of inventing numbers."
)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)


class ChatUnavailableError(AppError):
    status_code = 503
    code = "CHAT_UNAVAILABLE"


def _require_groq_key() -> str:
    # Checked on first use, so the API still starts when GROQ_API_KEY is missing.
    key = get_settings().groq_api_key
    if key is None:
        raise ChatUnavailableError("Chat is not configured (GROQ_API_KEY is empty).")
    return key.get_secret_value()


@lru_cache
def _client() -> groq.Groq:
    return groq.Groq(api_key=_require_groq_key(), max_retries=0)


@lru_cache
def _async_client() -> groq.AsyncGroq:
    return groq.AsyncGroq(api_key=_require_groq_key(), max_retries=0)


def _build_messages(body: ChatIn) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        *({"role": m.role, "content": m.content} for m in body.messages),
    ]


@router.post(
    "",
    summary="Chat with the AI assistant (streamed plain text)",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/plain": {}}, "description": "The reply, streamed"},
        401: {"description": "Not authenticated / invalid token"},
        429: {"description": "Too many requests"},
        502: {"description": "Groq rejected the request, e.g. a wrong key (CHAT_UNAVAILABLE)"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
def chat(request: Request, body: ChatIn, _user: CurrentUser) -> StreamingResponse:
    client = _client()
    messages = _build_messages(body)

    for model in MODELS:
        try:
            stream = iter(
                client.chat.completions.create(model=model, messages=messages, stream=True)
            )
            first = next(stream, None)  # a busy model fails here, before we start streaming
        except groq.APIStatusError as e:
            if e.status_code in RETRY_STATUS:
                continue  # busy or out of quota: try the next model
            raise ChatUnavailableError(
                f"Groq error {e.status_code}: {e.message}", status_code=502
            ) from e
        except groq.APIConnectionError:
            continue  # network hiccup or timeout: try the next model

        def gen(first=first, stream=stream) -> Iterator[str]:
            if first is not None:
                yield _text(first)
            for chunk in stream:
                yield _text(chunk)

        return StreamingResponse(gen(), media_type="text/plain; charset=utf-8")

    raise ChatUnavailableError("All AI models are busy right now. Try again in a minute.")


def _text(chunk) -> str:
    """The new text in one stream chunk ("" for role-only or final chunks)."""
    if not chunk.choices:
        return ""
    return chunk.choices[0].delta.content or ""


def _sse_event(event_type: str, text: str) -> str:
    return f"data: {json.dumps({'type': event_type, 'text': text})}\n\n"


def _chunk_events(chunk: Any) -> Iterator[str]:
    if chunk.choices:
        delta = chunk.choices[0].delta
        reasoning = getattr(delta, "reasoning", None)
        if reasoning:
            yield _sse_event("thinking", reasoning)
        content = getattr(delta, "content", None)
        if content:
            yield _sse_event("token", content)
    x_groq = getattr(chunk, "x_groq", None)
    x_error = getattr(x_groq, "error", None) if x_groq is not None else None
    if x_error:
        yield _sse_event("error", x_error)


async def _close_stream(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        res = close()
        if inspect.isawaitable(res):
            await res


def _stream_error_text(exc: Exception) -> str:
    if isinstance(exc, groq.APIStatusError):
        return f"Groq error {exc.status_code}: {exc.message}"
    if isinstance(exc, groq.APIConnectionError):
        return "Connection to AI provider lost."
    return "An unexpected error occurred while streaming."


@router.post(
    "/stream",
    summary="Chat with the AI assistant (SSE token stream)",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "SSE stream of thinking, token, and error events",
        },
        401: {"description": "Not authenticated / invalid token"},
        429: {"description": "Too many requests"},
        502: {"description": "Groq rejected the request, e.g. a wrong key (CHAT_UNAVAILABLE)"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
async def chat_stream(request: Request, body: ChatIn, _user: CurrentUser) -> StreamingResponse:
    client = _async_client()
    messages = _build_messages(body)

    for model in MODELS:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if model in REASONING_MODELS:
            kwargs["reasoning_effort"] = "low"
            kwargs["include_reasoning"] = True

        raw_stream = None
        try:
            raw_stream = await client.chat.completions.create(**kwargs)
            stream = aiter(raw_stream)
            first = await anext(stream, None)  # busy/auth failure happens before headers are sent
        except groq.APIStatusError as e:
            await _close_stream(raw_stream)
            if e.status_code in RETRY_STATUS:
                continue
            raise ChatUnavailableError(
                f"Groq error {e.status_code}: {e.message}", status_code=502
            ) from e
        except groq.APIConnectionError:
            await _close_stream(raw_stream)
            continue

        async def gen(first=first, stream=stream, raw_stream=raw_stream) -> AsyncIterator[str]:
            disconnected = False
            try:
                if first is not None:
                    for event in _chunk_events(first):
                        yield event
                async for chunk in stream:
                    for event in _chunk_events(chunk):
                        yield event
            except asyncio.CancelledError:
                disconnected = True
                raise
            except Exception as exc:
                logger.exception("chat stream failed", exc_info=exc)
                yield _sse_event("error", _stream_error_text(exc))
            finally:
                await _close_stream(raw_stream)
            if not disconnected:
                yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    raise ChatUnavailableError("All AI models are busy right now. Try again in a minute.")
