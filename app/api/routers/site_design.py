"""`/api/v1/site-design` — suggestions and assistant-made sites.

The same actions the AI assistant uses (chat tools, agents, MCP). Nothing here edits or deletes
an existing site: create / variant / merge make NEW sites (`origin = "assistant"`), and a delete
is a proposal (only for assistant sites) that only `POST /proposals/apply` carries out.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import CurrentUser, DbSession
from app.schemas.site_design import (
    ApplyOut,
    ApplyProposalIn,
    BestSiteIn,
    DesignResultOut,
    DesignSiteIn,
    LocationCheckOut,
    MergeIn,
    ProposalOut,
    RegionOut,
    SiteSuggestionsOut,
    SuggestIn,
    SuggestionsOut,
    VariantIn,
)
from app.services import site_design_service as design

router = APIRouter(prefix="/site-design", tags=["site design"])

_401 = {401: {"description": "Not authenticated / invalid token"}}
_404 = {404: {"description": "Unknown site id, or not yours (SITE_NOT_FOUND)"}}
_422 = {422: {"description": "Validation error (VALIDATION_ERROR, details.fields)"}}
_409 = {409: {"description": "Too many assistant sites (AI_SITE_LIMIT)"}}


@router.get("/regions", response_model=list[RegionOut], summary="Named regions", responses=_401)
def regions(user: CurrentUser) -> list[RegionOut]:
    return design.list_regions()


@router.get(
    "/suggestions",
    response_model=SuggestionsOut,
    summary="Rank candidate locations in a region (nothing is saved)",
    responses={**_401, **_422},
)
def suggestions(
    db: DbSession, user: CurrentUser, query: Annotated[SuggestIn, Query()]
) -> SuggestionsOut:
    return design.suggest_locations(db, user, query)


@router.get(
    "/check",
    response_model=LocationCheckOut,
    summary="Check one place: depth, distance, cautions, yield (nothing is saved)",
    responses={**_401, **_422},
)
def check(
    db: DbSession,
    user: CurrentUser,
    near: Annotated[str | None, Query(max_length=60)] = None,
    lat: Annotated[float | None, Query(ge=-90, le=90, allow_inf_nan=False)] = None,
    lon: Annotated[float | None, Query(ge=-180, le=180, allow_inf_nan=False)] = None,
) -> LocationCheckOut:
    return design.check_location(db, user, near=near, lat=lat, lon=lon)


@router.get(
    "/sites/{site_id}/suggestions",
    response_model=SiteSuggestionsOut,
    summary="Suggested changes for one of your sites (nothing is changed)",
    responses={**_401, **_404},
)
def site_suggestions(site_id: uuid.UUID, db: DbSession, user: CurrentUser) -> SiteSuggestionsOut:
    return design.suggest_site_changes(db, user, site_id)


@router.post(
    "/sites",
    response_model=DesignResultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create an assistant site at a place",
    responses={**_401, **_422, **_409},
)
def create(body: DesignSiteIn, db: DbSession, user: CurrentUser) -> DesignResultOut:
    return design.create_design_site(db, user, body)


@router.post(
    "/best-site",
    response_model=DesignResultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a site at the best place in an area",
    responses={**_401, **_422, **_409},
)
def best_site(body: BestSiteIn, db: DbSession, user: CurrentUser) -> DesignResultOut:
    return design.create_best_site(db, user, body)


@router.post(
    "/sites/{site_id}/variant",
    response_model=DesignResultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a NEW site from one of yours with changes (the source is untouched)",
    responses={**_401, **_404, **_422, **_409},
)
def variant(
    site_id: uuid.UUID, body: VariantIn, db: DbSession, user: CurrentUser
) -> DesignResultOut:
    return design.create_variant(db, user, site_id, body)


@router.post(
    "/merge",
    response_model=DesignResultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a NEW site holding the turbines of 2-5 sites (the sources are kept)",
    responses={
        **_401,
        **_404,
        **_422,
        **_409,
    },
)
def merge(body: MergeIn, db: DbSession, user: CurrentUser) -> DesignResultOut:
    return design.merge_sites(db, user, body)


@router.post(
    "/sites/{site_id}/delete-proposal",
    response_model=ProposalOut,
    summary="Propose deleting an assistant site (nothing is deleted yet)",
    responses={
        **_401,
        **_404,
        403: {"description": "Not an assistant site (SITE_PROTECTED)"},
    },
)
def delete_proposal(site_id: uuid.UUID, db: DbSession, user: CurrentUser) -> ProposalOut:
    return design.propose_delete(db, user, site_id)


@router.post(
    "/proposals/apply",
    response_model=ApplyOut,
    summary="Apply a proposal (the user's confirmation)",
    responses={
        **_401,
        **_404,
        400: {"description": "Invalid or expired proposal (PROPOSAL_INVALID/_EXPIRED)"},
        403: {"description": "Not your proposal, or not an assistant site"},
    },
)
def apply(body: ApplyProposalIn, db: DbSession, user: CurrentUser) -> ApplyOut:
    return design.apply_proposal(db, user, body.proposal_id)
