"""`/api/v1/docs/search` — pgvector semantic search over AEOLUS RAG documentation."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser, DbSession
from app.schemas.docs import DocSearchOut
from app.services import rag_service

router = APIRouter(prefix="/docs", tags=["docs"])

_401 = {401: {"description": "Not authenticated / invalid token"}}
_422 = {422: {"description": "Validation error (VALIDATION_ERROR, details.fields)"}}
_503 = {503: {"description": "GEMINI_API_KEY missing or embeddings unavailable (RAG_UNAVAILABLE)"}}


@router.get(
    "/search",
    response_model=DocSearchOut,
    summary="Search AEOLUS methodology, site, and caveat documentation via pgvector",
    responses={
        **_401,
        **_422,
        502: {"description": "Gemini embeddings rejected the request (RAG_UNAVAILABLE)"},
        **_503,
    },
)
def search_docs(
    db: DbSession,
    _user: CurrentUser,
    q: Annotated[
        str,
        Query(min_length=1, max_length=500, description="Natural-language search query."),
    ],
    limit: Annotated[
        int,
        Query(ge=1, le=20, description="Maximum number of chunks to return (default 4)."),
    ] = rag_service.DEFAULT_TOP_K,
) -> DocSearchOut:
    hits = rag_service.search_docs(db, q, limit=limit)
    return DocSearchOut(query=q.strip(), count=len(hits), results=hits)
