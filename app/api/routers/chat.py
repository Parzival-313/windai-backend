"""`/api/v1/chat` — AI assistant (Groq), streamed as plain text.

Login required. No history is stored: the client sends the whole conversation each time.
Tries the models in `MODELS` in order and skips one that is busy or out of quota.
In Go terms: Groq's SDK is an OpenAI-style HTTP client; we just range over its stream.
"""

from collections.abc import Iterator
from functools import lru_cache
from typing import Literal

import groq
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.rate_limit import chat_limit, limiter

router = APIRouter(prefix="/chat", tags=["chat"])

# Groq production models (console.groq.com/docs/models, 2026-12-01). First = preferred.
MODELS = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "llama-3.1-8b-instant"]

# Status codes worth trying the next model for: rate limit / quota, overloaded, server error.
RETRY_STATUS = {429, 498, 500, 502, 503}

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


@lru_cache
def _client() -> groq.Groq:
    # Created on first use, so the API still starts when GROQ_API_KEY is missing.
    key = get_settings().groq_api_key
    if key is None:
        raise ChatUnavailableError("Chat is not configured (GROQ_API_KEY is empty).")
    return groq.Groq(api_key=key.get_secret_value(), max_retries=0)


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
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages += [{"role": m.role, "content": m.content} for m in body.messages]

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
