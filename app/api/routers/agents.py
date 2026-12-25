"""Agent-framework routes (PydanticAI, OpenAI Agents SDK, smolagents). All need a Bearer token and
are rate limited like /chat. The libraries are optional: without them a call answers
`503 AGENTS_UNAVAILABLE`; without a Groq key, `503 CHAT_UNAVAILABLE`.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agents import anomaly_agent, handoff_agent, pydantic_agent
from app.api.deps import CurrentUser, DbSession
from app.core.rate_limit import chat_limit, limiter
from app.schemas.anomaly import AnomalyScenario
from app.services import site_service

router = APIRouter(tags=["agents"])

_ERRORS = {
    401: {"description": "Not authenticated / invalid token"},
    404: {"description": "SITE_NOT_FOUND (also for another user's site)"},
    429: {"description": "Too many requests"},
    502: {"description": "AGENT_OUTPUT_INVALID or TOOL_FAILURE"},
    503: {"description": "CHAT_UNAVAILABLE (no Groq key) or AGENTS_UNAVAILABLE (library missing)"},
    504: {"description": "AGENT_TIMEOUT"},
}


class AnalyzeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=1000)
    site_id: uuid.UUID | None = None


class HandoffIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[handoff_agent.Message] = Field(min_length=1, max_length=20)
    site_id: uuid.UUID | None = None


class ExplainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: uuid.UUID
    scenario: AnomalyScenario = "spike"


@router.post(
    "/agents/analyze",
    response_model=pydantic_agent.AnalyzeOut,
    summary="PydanticAI: typed site brief whose numbers are checked against the tools",
    responses=_ERRORS,
)
@limiter.limit(chat_limit)
def analyze(
    request: Request, body: Annotated[AnalyzeIn, Body()], db: DbSession, user: CurrentUser
) -> pydantic_agent.AnalyzeOut:
    question = body.question
    if body.site_id is not None:
        site = site_service.get_site(db, user, body.site_id)  # 404 if not the caller's
        question = f"{question}\n(The active site is '{site.name}', id {site.id}.)"
    return pydantic_agent.analyze(user.id, question)


@router.post(
    "/chat/handoff",
    response_model=handoff_agent.HandoffOut,
    summary="OpenAI Agents SDK: triage agent hands off to a specialist agent",
    responses=_ERRORS,
)
@limiter.limit(chat_limit)
def chat_handoff(
    request: Request, body: Annotated[HandoffIn, Body()], db: DbSession, user: CurrentUser
) -> handoff_agent.HandoffOut:
    hint = None
    if body.site_id is not None:
        hint = str(site_service.get_site(db, user, body.site_id).id)
    return handoff_agent.run_handoff(user.id, body.messages, site_hint=hint)


@router.post(
    "/anomaly-lab/explain",
    response_model=anomaly_agent.ExplainOut,
    summary="smolagents ToolCallingAgent explains the SIMULATED anomaly lab",
    responses=_ERRORS,
)
@limiter.limit(chat_limit)
def anomaly_explain(
    request: Request, body: Annotated[ExplainIn, Body()], db: DbSession, user: CurrentUser
) -> anomaly_agent.ExplainOut:
    site = site_service.get_site(db, user, body.site_id)
    return anomaly_agent.explain(user.id, str(site.id), body.scenario)
