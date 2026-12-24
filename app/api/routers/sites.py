"""`/api/v1/sites` — sites, their turbine layouts, and turbine drags.

Every route needs a bearer token (`CurrentUser`) and only sees the caller's own sites.
Turbines are addressed by label (`T01`) inside a site.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Query, Request, Response, status

from app.api.deps import CurrentUser, DbSession
from app.core.rate_limit import chat_limit, limiter
from app.schemas.aep import SiteYieldOut
from app.schemas.forecast import ForecastHours, SiteForecastOut
from app.schemas.ml import SiteYieldMLOut
from app.schemas.resource import SiteResourceOut
from app.schemas.sites import (
    COUNT_MAX,
    LayoutGenerate,
    SiteCreate,
    SiteOut,
    SitePatch,
    TurbineIn,
    TurbineMove,
    TurbineOut,
)
from app.schemas.summary import SiteSummaryIn, SiteSummaryOut
from app.schemas.what_if import SiteWhatIfOut, WhatIfIn
from app.services import (
    forecast_service,
    ml_service,
    resource_service,
    site_service,
    summary_service,
    what_if_service,
    yield_service,
)

router = APIRouter(prefix="/sites", tags=["sites"])

_401 = {401: {"description": "Not authenticated / invalid token"}}
_404 = {404: {"description": "Unknown site id, or not yours (SITE_NOT_FOUND)"}}
_422 = {422: {"description": "Validation error (VALIDATION_ERROR, details.fields)"}}


@router.get("", response_model=list[SiteOut], summary="List your sites", responses=_401)
def list_sites(user: CurrentUser, db: DbSession) -> list[SiteOut]:
    return [site_service.site_out(s) for s in site_service.list_sites(db, user)]


@router.post(
    "",
    response_model=SiteOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a site and generate its layout",
    responses={**_401, **_422},
)
def create_site(body: SiteCreate, user: CurrentUser, db: DbSession) -> SiteOut:
    return site_service.site_out(site_service.create_site(db, user, body))


@router.get(
    "/{site_id}", response_model=SiteOut, summary="Get one site", responses={**_401, **_404}
)
def get_site(site_id: uuid.UUID, user: CurrentUser, db: DbSession) -> SiteOut:
    return site_service.site_out(site_service.get_site(db, user, site_id))


@router.get(
    "/{site_id}/resource",
    response_model=SiteResourceOut,
    summary="Wind resource of a site (study-area grid cell at sea, else the nearest reference)",
    responses={**_401, **_404},
)
def get_site_resource(site_id: uuid.UUID, user: CurrentUser, db: DbSession) -> SiteResourceOut:
    return resource_service.get_site_resource(db, user, site_id)


@router.get(
    "/{site_id}/yield",
    response_model=SiteYieldOut,
    summary="Compute screening-level physics energy yield (AEP and capacity factor) for a site",
    responses={**_401, **_404},
)
def get_site_yield(site_id: uuid.UUID, user: CurrentUser, db: DbSession) -> SiteYieldOut:
    return yield_service.get_site_yield(db, user, site_id)


@router.get(
    "/{site_id}/yield/ml",
    response_model=SiteYieldMLOut,
    summary="Compute ML-corrected screening energy yield (upper-range scenario) for a site",
    responses={**_401, **_404},
)
def get_site_yield_ml(site_id: uuid.UUID, user: CurrentUser, db: DbSession) -> SiteYieldMLOut:
    return ml_service.get_site_yield_ml(db, user, site_id)


@router.get(
    "/{site_id}/forecast",
    response_model=SiteForecastOut,
    summary="Get 24/48/72-hour Open-Meteo wind forecast and estimated turbine generation",
    responses={
        **_401,
        **_404,
        **_422,
        503: {"description": "External weather provider unavailable (FORECAST_UNAVAILABLE)"},
    },
)
def get_site_forecast(
    site_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    hours: Annotated[
        ForecastHours,
        Query(description="Forecast window in hours (24, 48, or 72)."),
    ] = 24,
) -> SiteForecastOut:
    return forecast_service.get_site_forecast(db, user, site_id, hours=hours)


@router.post(
    "/{site_id}/what-if",
    response_model=SiteWhatIfOut,
    summary="Simulate a hypothetical turbine count (and optional class) without saving",
    responses={
        **_401,
        404: {"description": "SITE_NOT_FOUND or TURBINE_CLASS_NOT_FOUND"},
        **_422,
    },
)
def simulate_site_what_if(
    site_id: uuid.UUID,
    body: WhatIfIn,
    user: CurrentUser,
    db: DbSession,
) -> SiteWhatIfOut:
    return what_if_service.simulate_site_what_if(
        db,
        user,
        site_id,
        count=body.count,
        turbine_class_id=body.turbine_class_id,
    )


@router.post(
    "/{site_id}/summary",
    response_model=SiteSummaryOut,
    summary="Generate an AI executive screening summary for a site (English or Bangla)",
    responses={
        **_401,
        **_404,
        **_422,
        429: {"description": "Too many requests (RATE_LIMITED)"},
        502: {"description": "Groq rejected the request, e.g. a wrong key (CHAT_UNAVAILABLE)"},
        503: {"description": "No key configured, or every model is busy (CHAT_UNAVAILABLE)"},
    },
)
@limiter.limit(chat_limit)
def generate_site_summary(
    request: Request,
    site_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    body: SiteSummaryIn | None = None,
) -> SiteSummaryOut:
    req = body if body is not None else SiteSummaryIn()
    return summary_service.generate_site_summary(db, user, site_id, req.language)


@router.patch(
    "/{site_id}",
    response_model=SiteOut,
    summary="Edit a site (regenerates the layout when location or shape changes)",
    responses={**_401, **_404, **_422},
)
def update_site(site_id: uuid.UUID, body: SitePatch, user: CurrentUser, db: DbSession) -> SiteOut:
    return site_service.site_out(site_service.update_site(db, user, site_id, body))


@router.delete(
    "/{site_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a site and its turbines",
    responses={**_401, **_404},
)
def delete_site(site_id: uuid.UUID, user: CurrentUser, db: DbSession) -> Response:
    site_service.delete_site(db, user, site_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{site_id}/turbines",
    response_model=list[TurbineOut],
    summary="List a site's turbines",
    responses={**_401, **_404},
)
def list_turbines(site_id: uuid.UUID, user: CurrentUser, db: DbSession) -> list[TurbineOut]:
    return site_service.turbines_out(site_service.get_site(db, user, site_id))


@router.put(
    "/{site_id}/turbines",
    response_model=list[TurbineOut],
    summary="Replace the whole turbine list",
    responses={**_401, **_404, **_422},
)
def replace_turbines(
    site_id: uuid.UUID,
    body: Annotated[list[TurbineIn], Body(max_length=COUNT_MAX)],
    user: CurrentUser,
    db: DbSession,
) -> list[TurbineOut]:
    site = site_service.replace_turbines(db, user, site_id, body)
    return site_service.turbines_out(site)


@router.post(
    "/{site_id}/layout/generate",
    response_model=SiteOut,
    summary="Regenerate the layout (keepManual=false is the browser's Regenerate)",
    responses={**_401, **_404, **_422},
)
def generate_layout(
    site_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    body: LayoutGenerate | None = None,
) -> SiteOut:
    keep_manual = body.keep_manual if body is not None else False
    site = site_service.regenerate_layout(db, user, site_id, keep_manual=keep_manual)
    return site_service.site_out(site)


@router.patch(
    "/{site_id}/turbines/{label}",
    response_model=TurbineOut,
    summary="Move one turbine (a drag): sets manual=true",
    responses={
        **_401,
        404: {"description": "SITE_NOT_FOUND or TURBINE_NOT_FOUND"},
        **_422,
    },
)
def move_turbine(
    site_id: uuid.UUID, label: str, body: TurbineMove, user: CurrentUser, db: DbSession
) -> TurbineOut:
    site, turbine = site_service.move_turbine(db, user, site_id, label, body.lat, body.lon)
    return site_service.turbine_out(site, turbine)
