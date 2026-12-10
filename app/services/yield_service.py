"""Site physics yield calculation service.

Reusable across API routers, P4 ML correction, P5 chat tools, B2 what-if scenarios,
and Shadman's MCP server.
"""

import uuid

from sqlalchemy.orm import Session

from app.models.site import Site
from app.models.user import User
from app.physics import aep
from app.schemas.aep import SiteYieldOut
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import resource_service, site_service, turbine_service


def compute_site_yield(
    db: Session,
    site: Site,
    *,
    n_turbines_override: int | None = None,
    turbine_class_id_override: str | None = None,
) -> SiteYieldOut:
    """Compute screening-level physics AEP and capacity factor for a persisted `Site`."""
    lat, lon = site_service.point_lat_lon(site.center)
    resource = resource_service.get_resource_for_coords(lat, lon, site_id=site.id)
    class_id = turbine_class_id_override or site.turbine_class_id
    cls = turbine_service.get_class(db, class_id)
    n_turbines = len(site.turbines) if n_turbines_override is None else n_turbines_override

    result = aep.compute_physics_yield(
        n_turbines=n_turbines,
        curve=cls,
        weibull_a=resource.weibull_a,
        weibull_k=resource.weibull_k,
        air_density=resource.air_density,
    )
    return SiteYieldOut(
        site_id=site.id,
        matched_reference=resource.matched_reference,
        turbine_class_id=cls.id,
        n_turbines=result.n_turbines,
        rated_power_kw=result.rated_power_kw,
        physics_aep_mwh=round(result.physics_aep_mwh, 1),
        physics_cf=round(result.physics_cf, 6),
        disclaimer=DEMO_DISCLAIMER,
    )


def get_site_yield(db: Session, owner: User, site_id: uuid.UUID) -> SiteYieldOut:
    """Fetch an owner-scoped site and return its screening-level physics yield."""
    site = site_service.get_site(db, owner, site_id)
    return compute_site_yield(db, site)
