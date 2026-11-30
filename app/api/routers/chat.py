"""`/api/v1/chat` — AI assistant (Google Gemini), streamed as plain text.

Login required. No history is stored: the client sends the whole conversation each time.
Tries the models in `MODELS` in order and skips one that is busy (503) or out of quota (429).
"""

from collections.abc import Iterator
from functools import lru_cache
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.rate_limit import chat_limit, limiter

router = APIRouter(prefix="/chat", tags=["chat"])

MODELS = ["gemini-3.5-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite"]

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
def _client() -> genai.Client:
    # Created on first use, so the API still starts when GEMINI_API_KEY is missing.
    key = get_settings().gemini_api_key
    if key is None:
        raise ChatUnavailableError("Chat is not configured (GEMINI_API_KEY is empty).")
    return genai.Client(api_key=key.get_secret_value())


@router.post(
    "",
    summary="Chat with the AI assistant (streamed plain text)",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/plain": {}}, "description": "The reply, streamed"},
        401: {"description": "Not authenticated / invalid token"},
        429: {"description": "Too many requests"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
def chat(request: Request, body: ChatIn, _user: CurrentUser) -> StreamingResponse:
    client = _client()
    contents = [
        types.Content(
            role="model" if m.role == "assistant" else "user",
            parts=[types.Part(text=m.content)],
        )
        for m in body.messages
    ]
    config = types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT)

    for model in MODELS:
        try:
            stream = client.models.generate_content_stream(
                model=model, contents=contents, config=config
            )
            first = next(stream, None)  # a busy model fails here, before we start streaming
        except genai_errors.APIError as e:
            if e.code in (429, 503):
                continue  # busy or out of quota: try the next model
            raise ChatUnavailableError(f"Gemini error: {e.message}", status_code=502) from e

        def gen(first=first, stream=stream) -> Iterator[str]:
            if first is not None:
                yield first.text or ""
            for chunk in stream:
                yield chunk.text or ""

        return StreamingResponse(gen(), media_type="text/plain; charset=utf-8")

    raise ChatUnavailableError("All AI models are busy right now. Try again in a minute.")
