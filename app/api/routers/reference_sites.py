"""`/api/v1/reference-sites` — read-only screening reference dataset (30 US + 10 BD)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser
from app.schemas.resource import DEMO_DISCLAIMER, ReferenceSiteListOut
from app.services import resource_service

router = APIRouter(prefix="/reference-sites", tags=["reference-sites"])

_401 = {401: {"description": "Not authenticated / invalid token"}}


@router.get(
    "",
    response_model=ReferenceSiteListOut,
    summary="List reference sites (30 labelled US + 10 unlabelled BD)",
    responses=_401,
)
def list_reference_sites(
    _user: CurrentUser,
    state: Annotated[
        str | None,
        Query(min_length=2, max_length=16, description="Optional state filter (e.g. BD, TX, IL)."),
    ] = None,
) -> ReferenceSiteListOut:
    items = resource_service.list_reference_sites(state=state)
    return ReferenceSiteListOut(count=len(items), sites=items, disclaimer=DEMO_DISCLAIMER)
