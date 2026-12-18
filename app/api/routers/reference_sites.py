"""`/api/v1/reference-sites` — read-only screening reference dataset (30 US + 10 BD)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser, DbSession
from app.schemas.ranking import BangladeshRankingOut, RankMetric
from app.schemas.resource import DEMO_DISCLAIMER, ReferenceSiteListOut
from app.services import ranking_service, resource_service

router = APIRouter(prefix="/reference-sites", tags=["reference-sites"])

_401 = {401: {"description": "Not authenticated / invalid token"}}
_404 = {404: {"description": "Unknown turbine class id (TURBINE_CLASS_NOT_FOUND)"}}
_422 = {422: {"description": "Validation error (VALIDATION_ERROR, details.fields)"}}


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


@router.get(
    "/rank",
    response_model=BangladeshRankingOut,
    summary="Rank the 10 Bangladesh screening reference sites",
    responses={**_401, **_404, **_422},
)
def rank_bangladesh_sites(
    _user: CurrentUser,
    db: DbSession,
    sort_by: Annotated[
        RankMetric,
        Query(
            description=(
                "Metric to rank by descending "
                "(physics_cf, corrected_cf, mean_ws_ms, physics_aep_mwh, corrected_aep_mwh)."
            )
        ),
    ] = ranking_service.DEFAULT_SORT_BY,
    turbine_class_id: Annotated[
        str,
        Query(
            min_length=1,
            max_length=32,
            description="Turbine class id to evaluate (defaults to g36).",
        ),
    ] = ranking_service.DEFAULT_TURBINE_CLASS_ID,
) -> BangladeshRankingOut:
    return ranking_service.rank_bangladesh_sites(
        db,
        sort_by=sort_by,
        turbine_class_id=turbine_class_id,
    )
