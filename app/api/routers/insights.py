"""AI insights, site scores and the opportunity map."""

import uuid
from typing import Any

from fastapi import APIRouter, Request, Response

from app.api.deps import CurrentUser, DbSession
from app.core.rate_limit import insight_limit, limiter
from app.schemas.insight import HeatmapOut, InsightIn, InsightOut, SiteScoreOut
from app.schemas.site_design import TryIn, TryPlantIn
from app.services import atlas_service, insight_service, site_service, wind_facts

router = APIRouter(tags=["insights"])

_401 = {401: {"description": "Not authenticated / invalid token"}}
_404 = {404: {"description": "Unknown site id, or not yours (SITE_NOT_FOUND)"}}


@router.get(
    "/site-design/atlas",
    summary="Saved analysis of the whole study area (public)",
    response_class=Response,
    responses={200: {"content": {"application/json": {}}}},
)
def atlas(request: Request) -> Response:
    headers = {"Cache-Control": "public, max-age=3600", "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        headers["Content-Encoding"] = "gzip"
        return Response(atlas_service.atlas_gzip(), media_type="application/json", headers=headers)
    return Response(atlas_service.atlas_json(), media_type="application/json", headers=headers)


@router.post(
    "/site-design/try",
    summary="Best places at sea for a plant size, with energy and cost (public, saves nothing)",
    responses={
        422: {"description": "Invalid input, or no suitable place"},
        429: {"description": "Too many requests"},
    },
)
@limiter.limit("240/minute")  # one Wi-Fi is one address, and each slider move asks again
def try_search(request: Request, body: TryIn, db: DbSession) -> dict[str, Any]:
    return wind_facts.try_search(db, body)


@router.post(
    "/site-design/plant",
    summary="Pre-feasibility check of a virtual wind plant at sea (public, saves nothing)",
    responses={
        422: {"description": "Invalid input, or a place where no plant can stand"},
        429: {"description": "Too many requests"},
    },
)
@limiter.limit("240/minute")
def try_plant(request: Request, body: TryPlantIn, db: DbSession) -> dict[str, Any]:
    return wind_facts.try_plant(db, body)


@router.get(
    "/site-design/heatmap",
    response_model=HeatmapOut,
    summary="Opportunity of every ~5 km sea cell",
    responses=_401,
)
def heatmap(db: DbSession, user: CurrentUser) -> HeatmapOut:
    return insight_service.heatmap(db)


@router.get(
    "/site-design/scores",
    response_model=list[SiteScoreOut],
    summary="Score of each of your sites, best first",
    responses=_401,
)
def scores(db: DbSession, user: CurrentUser) -> list[SiteScoreOut]:
    return insight_service.score_all(db, user)


@router.get(
    "/sites/{site_id}/score",
    response_model=SiteScoreOut,
    summary="Score of one site and what it is made of",
    responses={**_401, **_404},
)
def score(site_id: uuid.UUID, db: DbSession, user: CurrentUser) -> SiteScoreOut:
    return insight_service.score_site(db, site_service.get_site(db, user, site_id))


@router.post(
    "/sites/{site_id}/insight",
    response_model=InsightOut,
    summary="Short AI insight on one topic, with its numbers checked",
    responses={**_401, **_404, 429: {"description": "Too many requests"}},
)
@limiter.limit(insight_limit)
def insight(
    request: Request, site_id: uuid.UUID, body: InsightIn, db: DbSession, user: CurrentUser
) -> InsightOut:
    return insight_service.site_insight(db, user, site_id, body.topic, body.assumptions)
