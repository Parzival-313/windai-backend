"""Reference sites and site wind resource lookup services.

Loads `app/data/reference_sites.json` once in memory and exposes pure/reusable helpers
for API routers, downstream physics/ML/chat services, and MCP tools.
"""

import json
import uuid
from functools import lru_cache
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.user import User
from app.physics.geo import distance_m
from app.schemas.resource import (
    DEMO_DISCLAIMER,
    MatchedReferenceOut,
    ReferenceSiteOut,
    SiteResourceOut,
)
from app.services import site_service

REFERENCE_SITES_PATH = Path(__file__).resolve().parents[1] / "data" / "reference_sites.json"


@lru_cache(maxsize=1)
def load_reference_sites() -> tuple[ReferenceSiteOut, ...]:
    """Load and validate all reference sites from disk once per process."""
    raw = json.loads(REFERENCE_SITES_PATH.read_text(encoding="utf-8"))
    return tuple(ReferenceSiteOut.model_validate(item) for item in raw)


def list_reference_sites(*, state: str | None = None) -> list[ReferenceSiteOut]:
    """Return all reference sites, optionally filtered by state/country code (e.g. 'BD')."""
    sites = load_reference_sites()
    if state is None:
        return list(sites)
    target = state.strip().upper()
    return [s for s in sites if s.state.upper() == target]


def find_nearest_reference(lat: float, lon: float) -> tuple[ReferenceSiteOut, float]:
    """Return the nearest reference site and great-circle distance in metres."""
    sites = load_reference_sites()
    if not sites:
        raise RuntimeError("Reference sites dataset is empty.")

    nearest = sites[0]
    min_dist = distance_m(lat, lon, nearest.lat, nearest.lon)
    for ref in sites[1:]:
        dist = distance_m(lat, lon, ref.lat, ref.lon)
        if dist < min_dist:
            nearest = ref
            min_dist = dist
    return nearest, round(min_dist, 1)


def get_resource_for_coords(lat: float, lon: float, *, site_id: uuid.UUID) -> SiteResourceOut:
    """Build a SiteResourceOut by matching (lat, lon) to the nearest reference row."""
    ref, dist_m = find_nearest_reference(lat, lon)
    return SiteResourceOut(
        site_id=site_id,
        matched_reference=MatchedReferenceOut(
            code=ref.code,
            name=ref.name,
            state=ref.state,
            distance_m=dist_m,
        ),
        weibull_a=ref.weibull_a,
        weibull_k=ref.weibull_k,
        mean_ws_ms=ref.mean_ws_ms,
        dominant_dir_deg=ref.dominant_dir_deg,
        quarterly_mean_ws=ref.quarterly_mean_ws,
        monthly_std_ms=ref.monthly_std_ms,
        air_density=ref.air_density,
        disclaimer=DEMO_DISCLAIMER,
    )


def get_site_resource(db: Session, owner: User, site_id: uuid.UUID) -> SiteResourceOut:
    """Fetch an owner-scoped site and return its nearest-reference wind resource."""
    site = site_service.get_site(db, owner, site_id)
    lat, lon = site_service.point_lat_lon(site.center)
    return get_resource_for_coords(lat, lon, site_id=site.id)
