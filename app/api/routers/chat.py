"""`/api/v1/chat` — site-aware AI assistant (Groq), streamed as plain text or SSE.

Login required. No history is stored: the client sends the whole conversation each time
(optionally with `site_id` for active site context). Delegates tool execution and
multi-round Groq streaming to `app/services/chat_service.py`.
"""

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.api.deps import CurrentUser, DbSession
from app.core.rate_limit import chat_limit, limiter
from app.schemas.chat import ChatIn, ChatMessage
from app.services import chat_service
from app.services.chat_service import (
    MODELS,
    REASONING_MODELS,
    RETRY_STATUS,
    SYSTEM_PROMPT,
    ChatUnavailableError,
)

router = APIRouter(prefix="/chat", tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}

# Re-export cached client factories so tests can monkeypatch or clear caches via this module.
_client = chat_service.get_client
_async_client = chat_service.get_async_client

__all__ = [
    "MODELS",
    "REASONING_MODELS",
    "RETRY_STATUS",
    "SSE_HEADERS",
    "SYSTEM_PROMPT",
    "ChatIn",
    "ChatMessage",
    "ChatUnavailableError",
    "_async_client",
    "_client",
    "chat",
    "chat_stream",
    "router",
]


@router.post(
    "",
    summary="Chat with the AI assistant (streamed plain text)",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/plain": {}}, "description": "The reply, streamed"},
        401: {"description": "Not authenticated / invalid token"},
        404: {"description": "Optional site_id not found or not owned by user"},
        429: {"description": "Too many requests"},
        502: {"description": "Groq rejected the request, e.g. a wrong key (CHAT_UNAVAILABLE)"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
def chat(
    request: Request,
    body: ChatIn,
    db: DbSession,
    user: CurrentUser,
) -> StreamingResponse:
    stream = chat_service.open_chat_text_stream(db, user, body, client=_client())
    return StreamingResponse(stream, media_type="text/plain; charset=utf-8")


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
        404: {"description": "Optional site_id not found or not owned by user"},
        429: {"description": "Too many requests"},
        502: {"description": "Groq rejected the request, e.g. a wrong key (CHAT_UNAVAILABLE)"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
async def chat_stream(
    request: Request,
    body: ChatIn,
    db: DbSession,
    user: CurrentUser,
) -> StreamingResponse:
    stream = await chat_service.open_chat_sse_stream(db, user, body, client=_async_client())
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)
