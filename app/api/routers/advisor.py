"""`/api/v1/advisor` — LangGraph wind-farm advisor endpoint (JWT-protected)."""

from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, DbSession
from app.core.rate_limit import chat_limit, limiter
from app.schemas.advisor import AdvisorIn, AdvisorOut
from app.services import advisor_service, chat_service

router = APIRouter(prefix="/advisor", tags=["advisor"])

# Re-export cached client factory so tests can monkeypatch or clear caches via this module.
_client = chat_service.get_client


@router.post(
    "",
    response_model=AdvisorOut,
    summary="Run the LangGraph technical wind-farm advisor",
    responses={
        401: {"description": "Not authenticated / invalid token"},
        422: {"description": "Validation error (invalid question, language, or >5 site_ids)"},
        429: {"description": "Too many requests"},
        502: {"description": "Groq rejected the request (CHAT_UNAVAILABLE)"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
def advise(
    request: Request,
    body: AdvisorIn,
    db: DbSession,
    user: CurrentUser,
) -> AdvisorOut:
    return advisor_service.run_advisor(db, user, body, client=_client())
