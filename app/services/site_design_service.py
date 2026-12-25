"""Site design: location and change suggestions, and assistant-made sites.

Rules (the user's, 2026-12-18):
- The assistant never edits an existing site. "Edit" creates a NEW site (a variant) and a merge
  creates a NEW combined site; the sources, and the seeded sample sites, stay untouched.
- New sites are created at once, marked `origin = "assistant"` (creating harms nothing).
- Deleting is only a signed proposal, only for an assistant site, applied by the user.

Locations: "the best site" is searched over every ~5 km sea cell of Bangladesh's waters
(`study_grid`): cells that are too deep, too close to a border and so on are ruled out, the rest
are ranked. The figures of the chosen places come from the same physics and AI services as the
rest of the API.

Used by the REST router, the chat tools, the agent ToolBox and the MCP server.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import jwt
import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, FieldValidationError
from app.core.security import JWT_ALGORITHM, JWT_ISSUER
from app.models.site import Site
from app.models.user import User
from app.physics.aep import HOURS_PER_YEAR, STD_AIR_DENSITY
from app.physics.geo import distance_m
from app.physics.layout import KEEP_OUT_D, generate_layout
from app.schemas.advisor import ASSUMPTION_LABEL
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.site_design import (
    ApplyOut,
    BestSiteIn,
    CandidateOut,
    DesignMetric,
    DesignResultOut,
    DesignSiteIn,
    LocationCheckOut,
    MergeIn,
    ProposalOut,
    RegionOut,
    SearchIn,
    SearchOut,
    SiteOptionOut,
    SiteSuggestionsOut,
    SizingOut,
    SuggestIn,
    SuggestionsOut,
    VariantIn,
    YieldMetricsOut,
)
from app.schemas.sites import (
    COUNT_MAX,
    NAME_MAX,
    RADIUS_MAX_M,
    RADIUS_MIN_M,
    SiteCreate,
    TurbineIn,
)
from app.services import (
    financial_service,
    ml_service,
    resource_service,
    site_service,
    study_grid,
    turbine_service,
)

# Named regions (south, north, west, east). The search covers the sea cells inside them.
REGIONS: dict[str, tuple[str, float, float, float, float]] = {
    "bay_of_bengal": ("Bay of Bengal (all of Bangladesh's sea)", 17.5, 23.0, 89.0, 92.7),
    "chittagong_coast": ("Sea off Chittagong to Cox's Bazar", 21.2, 23.0, 91.4, 92.2),
    "southern_tip": ("Sea off Teknaf and St. Martin's Island", 20.3, 21.2, 91.9, 92.5),
    "bangladesh": ("All of Bangladesh (sea areas)", 17.5, 26.7, 88.0, 92.7),
}
DEFAULT_REGION = "bay_of_bengal"
DEFAULT_COUNT = 20
WIDEST_SEARCH_KM = 400.0
MAX_ASSISTANT_SITES = 50  # per user: a runaway tool loop cannot flood the map
NEARBY_M = 3000.0
SUGGEST_LOCATION_KM = 60.0
CLOSE_PAIR_D = 2.0  # merged turbines from different sites closer than this many rotor D
FAR_REFERENCE_M = 25_000.0
PROPOSAL_TYPE = "site_proposal"
PROPOSAL_AUDIENCE = "aeolus-site-proposal"
PROPOSAL_MINUTES = 30


class SiteProtectedError(AppError):
    status_code = 403
    code = "SITE_PROTECTED"


class DesignLimitError(AppError):
    status_code = 409
    code = "AI_SITE_LIMIT"


class MergeError(AppError):
    status_code = 422
    code = "MERGE_NOT_POSSIBLE"


class ProposalError(AppError):
    status_code = 400
    code = "PROPOSAL_INVALID"


# --- metrics ------------------------------------------------------------------------------


def _to_metrics(out: Any) -> YieldMetricsOut:
    return YieldMetricsOut(
        turbine_class_id=out.turbine_class_id,
        n_turbines=out.n_turbines,
        installed_capacity_mw=round(out.n_turbines * out.rated_power_kw / 1000.0, 3),
        mean_ws_ms=out.mean_ws_ms,
        physics_aep_mwh=out.physics_aep_mwh,
        physics_cf=out.physics_cf,
        corrected_aep_mwh=out.corrected_aep_mwh,
        corrected_cf=out.corrected_cf,
        extrapolating=out.extrapolating,
        matched_reference=out.matched_reference.code,
    )


def metrics_at(db: Session, lat: float, lon: float, class_id: str, n: int) -> YieldMetricsOut:
    """Yield of a hypothetical site (nothing is saved: the Site object is never added)."""
    probe = Site(
        id=uuid.uuid4(),
        center=site_service.make_point(lat, lon),
        turbine_class_id=class_id,
        turbines=[],
    )
    return _to_metrics(ml_service.compute_site_yield_ml(db, probe, n_turbines_override=n))


def metrics_of(db: Session, site: Site) -> YieldMetricsOut:
    return _to_metrics(ml_service.compute_site_yield_ml(db, site))


def _score(m: YieldMetricsOut, metric: DesignMetric) -> float:
    return float(getattr(m, metric))


def _pct(new: float, old: float) -> float | None:
    return None if old == 0 else round((new - old) / old * 100.0, 2)


# --- regions and suggestions ----------------------------------------------------------------


def list_regions() -> list[RegionOut]:
    return [_region(code) for code in REGIONS]


def _region(code: str) -> RegionOut:
    key = (code or DEFAULT_REGION).strip().lower().replace(" ", "_").replace("-", "_")
    if key not in REGIONS:
        raise FieldValidationError(
            "region",
            f"Unknown region '{code}'. Use one of: {', '.join(REGIONS)}.",
            "unknown_region",
        )
    label, south, north, west, east = REGIONS[key]
    return RegionOut(code=key, label=label, south=south, north=north, west=west, east=east)


def _class_ids(db: Session, model: str | None) -> list[str]:
    if model:
        return [site_service._turbine_class(db, model).id]
    return [c.id for c in turbine_service.list_classes(db)]


def _nearby_site_name(sites: list[Site], lat: float, lon: float) -> str | None:
    for s in sites:
        s_lat, s_lon = site_service.point_lat_lon(s.center)
        if distance_m(lat, lon, s_lat, s_lon) <= NEARBY_M:
            return s.name
    return None


def _class_counts(
    db: Session,
    class_ids: list[str],
    *,
    count: int | None,
    target_mw: float | None,
    budget_bdt: float | None,
    capex_bdt_per_mw: float,
) -> dict[str, int | None]:
    """Turbines per class for the targets; classes that cannot meet them are left out.

    A MW target rounds up (at least that capacity), a budget rounds down (never over it).
    None = no target: the default count is used.
    """
    if count is not None and target_mw is not None:
        raise FieldValidationError(
            "targetMw", "Give a turbine count or a MW target, not both.", "conflict"
        )
    if target_mw is None and budget_bdt is None:
        return dict.fromkeys(class_ids, count)
    rated = {c.id: c.rated_kw / 1000.0 for c in turbine_service.list_classes(db)}
    counts: dict[str, int | None] = {}
    for class_id in class_ids:
        turbine_mw = rated[class_id]
        # The 1e-9 keeps exact multiples (36 MW / 3.6 MW) from rounding the wrong way.
        affordable = (
            COUNT_MAX
            if budget_bdt is None
            else math.floor(min(budget_bdt / (capex_bdt_per_mw * turbine_mw), COUNT_MAX) + 1e-9)
        )
        if target_mw is not None:
            n = math.ceil(min(target_mw / turbine_mw, COUNT_MAX + 1) - 1e-9)
        else:
            n = count or affordable
        if 1 <= n <= min(affordable, COUNT_MAX):
            counts[class_id] = n
    if counts:
        return counts
    smallest = min(rated[c] for c in class_ids)
    largest = max(rated[c] for c in class_ids)
    if target_mw is not None and target_mw > COUNT_MAX * largest:
        raise FieldValidationError(
            "targetMw",
            f"One site holds at most {COUNT_MAX} turbines ({COUNT_MAX * largest:g} MW).",
            "too_large",
        )
    need_mw = target_mw if target_mw is not None else (count or 1) * smallest
    raise FieldValidationError(
        "budgetBdt",
        f"The budget is too small: about {need_mw * capex_bdt_per_mw:,.0f} BDT or more is needed "
        f"for {need_mw:g} MW at {capex_bdt_per_mw:,.0f} BDT per MW.",
        "too_small",
    )


def _search_area(
    db: Session, owner: User | None, q: SearchIn, blocked: dict[str, np.ndarray]
) -> tuple[RegionOut, np.ndarray, str | None]:
    """(area, its cells, note): around a place, a site or a point, else a named region.

    When nothing around the place is suitable and the user set no radius, the search widens to
    the closest suitable sea and the note says so."""
    cols = study_grid.load().cols
    if q.near and (q.lat is not None or q.lon is not None):
        raise FieldValidationError("near", "Give near or lat/lon, not both.", "conflict")
    if (q.lat is None) != (q.lon is None):
        raise FieldValidationError("lat", "Give both lat and lon.", "missing")
    if q.near:
        name, lat, lon = _find_near(db, owner, q.near)
    elif q.lat is not None and q.lon is not None:
        name, lat, lon = f"{q.lat:g}, {q.lon:g}", q.lat, q.lon
    else:
        reg = _region(q.region)
        inside = (
            (cols["lat"] >= reg.south)
            & (cols["lat"] <= reg.north)
            & (cols["lon"] >= reg.west)
            & (cols["lon"] <= reg.east)
        )
        return reg, inside, None
    away = study_grid.distance_km(lat, lon)
    radius, note = q.within_km, None
    fits = away[~np.any(list(blocked.values()), axis=0)]
    if (
        "within_km" not in q.model_fields_set
        and len(fits)
        and radius < fits.min() <= WIDEST_SEARCH_KM
    ):
        radius = float(math.ceil(fits.min() / 10) * 10 + 20)
        note = (
            f"No suitable sea within {q.within_km:g} km of {name}: the closest is about "
            f"{fits.min():.0f} km away, so the search was widened to {radius:g} km."
        )
    area = away <= radius
    if not area.any():
        raise FieldValidationError(
            "near" if q.near else "lat",
            f"Bangladesh's sea is not within {radius:g} km of {name}. This search covers "
            "sea sites only; use a larger distance or a coastal place.",
            "no_sea",
        )
    reg = RegionOut(
        code="near",
        label=f"Sea within {radius:g} km of {name}",
        south=float(cols["lat"][area].min()),
        north=float(cols["lat"][area].max()),
        west=float(cols["lon"][area].min()),
        east=float(cols["lon"][area].max()),
    )
    return reg, area, note


def _find_near(db: Session, owner: User | None, near: str) -> tuple[str, float, float]:
    for site in site_service.list_sites(db, owner) if owner else []:
        if site.name.strip().lower() == near.strip().lower():
            return site.name, *site_service.point_lat_lon(site.center)
    place = study_grid.find_place(near)
    if place is None:
        raise FieldValidationError(
            "near",
            f"Unknown place '{near}'. Give lat/lon, one of your sites, or one of: "
            f"{', '.join([*study_grid.PLACES, *study_grid.INLAND])}.",
            "unknown_place",
        )
    return place


@lru_cache(maxsize=1)
def _cell_density() -> np.ndarray:
    """Air density per cell, from the nearest reference point (as in resource_service)."""
    refs = resource_service.list_reference_sites()
    nearest = np.argmin([study_grid.distance_km(r.lat, r.lon) for r in refs], axis=0)
    return np.array([r.air_density for r in refs])[nearest]


def _score_cells(
    db: Session, metric: DesignMetric, counts: dict[str, int]
) -> tuple[np.ndarray, list[str], np.ndarray]:
    """(best score per cell, class ids, index of the best class per cell)."""
    mean_ws = study_grid.load().cols["mean_ws_ms"]
    model = ml_service.load_ml_correction()
    factor = np.exp(model.intercept + model.coefficient * mean_ws)
    scores, capacity = [], []
    for class_id, n in counts.items():
        cls = turbine_service.get_class(db, class_id)
        cf = study_grid.capacity_factors(cls, STD_AIR_DENSITY) * _cell_density() / STD_AIR_DENSITY
        capacity.append(cf)
        if metric == "corrected_cf":
            scores.append(np.minimum(1.0, cf * factor))
        elif metric == "physics_aep_mwh":
            scores.append(cf * n * cls.rated_kw * HOURS_PER_YEAR / 1000.0)
        else:
            scores.append(cf)
    best = np.argmax(scores, axis=0)
    score = mean_ws if metric == "mean_ws_ms" else np.max(scores, axis=0)
    return score, list(counts), best


HOW_RANKED: dict[str, str] = {
    "balanced": "Places within 5 % of the best energy count as equal; the one nearest the coast "
    "comes first (shorter cable, easier access).",
    "energy": "Highest energy only.",
    "near_shore": "Among places within 15 % of the best energy, nearest the coast first.",
    "shallow": "Among places within 15 % of the best energy, shallowest first.",
    "fewer_cyclones": "Among places within 15 % of the best energy, fewest past cyclones first.",
}


def _no_match(
    region: RegionOut, area: np.ndarray, blocked: dict[str, np.ndarray]
) -> FieldValidationError:
    """Says which single limit, if dropped, would open places up."""
    opens = {}
    for reason in blocked:
        rest = [m for r, m in blocked.items() if r != reason]
        opens[reason] = int((area & ~np.any(rest, axis=0)).sum())
    useful = [f"'{r}' ({n} cells)" for r, n in sorted(opens.items(), key=lambda x: -x[1]) if n]
    hint = (
        f"Dropping one of these limits would open places: {', '.join(useful)}."
        if useful
        else "No single limit is the cause: try a wider area."
    )
    return FieldValidationError(
        "region",
        f"No suitable place in: {region.label} ({int(area.sum())} sea cells checked). {hint}",
        "no_match",
    )


def _best_reference(db: Session, class_id: str) -> tuple[str, float]:
    best = max(
        (metrics_at(db, r.lat, r.lon, class_id, 1).physics_cf, r.code)
        for r in resource_service.list_reference_sites(state="BD")
    )
    return site_service.BD_SITE_NAMES.get(best[1], best[1]), best[0]


def suggest_locations(db: Session, owner: User | None, q: SuggestIn) -> SuggestionsOut:
    """The best places in an area of the sea, far enough apart to be real alternatives.

    Without an owner (the open search on /docs) nobody's saved sites are read.

    With only a budget, plant sizes differ, so the default metric is annual energy.
    """
    if q.max_coast_km is not None and q.max_coast_km <= q.min_coast_km:
        raise FieldValidationError(
            "maxCoastKm", "The largest coast distance must exceed the smallest.", "conflict"
        )
    blocked = study_grid.blockers(
        max_depth_m=q.max_depth_m,
        min_coast_km=q.min_coast_km,
        max_coast_km=q.max_coast_km,
        min_depth_m=q.min_depth_m,
    )
    region, area, widened = _search_area(db, owner, q, blocked)
    if q.max_depth_m <= q.min_depth_m:
        raise FieldValidationError(
            "maxDepthM", "The largest depth must exceed the smallest.", "conflict"
        )
    metric = q.metric
    if metric is None:
        only_budget = q.budget_bdt is not None and q.target_mw is None and q.count is None
        metric = "physics_aep_mwh" if only_budget else "physics_cf"
    capex = q.capex_bdt_per_mw or financial_service.load_default_assumptions().capex_bdt_per_mw
    class_counts = _class_counts(
        db,
        _class_ids(db, q.model),
        count=q.count,
        target_mw=q.target_mw,
        budget_bdt=q.budget_bdt,
        capex_bdt_per_mw=capex,
    )
    counts = {c: n or DEFAULT_COUNT for c, n in class_counts.items()}
    sizing = None
    if q.target_mw is not None or q.budget_bdt is not None:
        sizing = SizingOut(
            target_mw=q.target_mw,
            budget_bdt=q.budget_bdt,
            capex_bdt_per_mw=capex,
            capex_label="given by the user" if q.capex_bdt_per_mw else ASSUMPTION_LABEL,
        )
    scores, class_ids, best_class = _score_cells(db, metric, counts)
    found = study_grid.find_cells(scores, area, blocked, priority=q.priority, limit=q.limit)
    if not found.cells:
        raise _no_match(region, area, blocked)
    own = site_service.list_sites(db, owner) if owner else []
    candidates = []
    for rank, i in enumerate(found.cells, start=1):
        cell = study_grid.load().row(i)
        lat, lon = cell["lat"], cell["lon"]
        class_id = class_ids[best_class[i]]
        cls = turbine_service.get_class(db, class_id)
        m = metrics_at(db, lat, lon, class_id, counts[class_id])
        candidates.append(
            CandidateOut(
                rank=rank,
                code=m.matched_reference,
                name=study_grid.describe(lat, lon),
                lat=lat,
                lon=lon,
                turbine_class_id=class_id,
                turbine=f"{cls.rated_kw / 1000:g} MW, {cls.rotor_d_m:g} m rotor",
                suggested_count=counts[class_id],
                suggested_layout_dir=round(cell["dir_deg"]) % 360,
                metrics=m,
                depth_m=cell["depth_m"],
                coast_km=cell["coast_km"],
                cyclones=int(cell["cyclones"]),
                notes=list(study_grid.problems_at(lat, lon)),
                estimated_capex_bdt=round(m.installed_capacity_mw * capex) if sizing else None,
                existing_site_nearby=_nearby_site_name(own, lat, lon),
            )
        )
    ref_name, ref_cf = _best_reference(db, candidates[0].turbine_class_id)
    return SuggestionsOut(
        region=region,
        metric=metric,
        search=SearchOut(
            cells_searched=found.searched,
            cells_suitable=found.suitable,
            excluded=found.excluded,
            priority=q.priority,
            strongest_wind_ms=float(study_grid.load().cols["mean_ws_ms"][area].max()),
            how_ranked=HOW_RANKED[q.priority],
            widened=widened,
            best_reference=ref_name,
            best_reference_cf=ref_cf,
        ),
        candidates=candidates,
        sizing=sizing,
        disclaimer=DEMO_DISCLAIMER,
    )


def check_location(
    db: Session, owner: User, *, near: str | None, lat: float | None, lon: float | None
) -> LocationCheckOut:
    """Is this point a good place? Depth, distance, cautions, yield and how it compares."""
    if near:
        place, lat, lon = _find_near(db, owner, near)
    elif lat is None or lon is None:
        raise FieldValidationError("lat", "Give a place name, or both lat and lon.", "missing")
    else:
        place = study_grid.describe(lat, lon)
    problems = list(study_grid.problems_at(lat, lon))
    cell = study_grid.cell_at(lat, lon)
    out = LocationCheckOut(
        lat=lat,
        lon=lon,
        place=place,
        at_sea=cell is not None,
        problems=problems,
        disclaimer=DEMO_DISCLAIMER,
    )
    if not study_grid.in_bangladesh(lat, lon) or study_grid.SUNDARBANS_WARNING in problems:
        return out  # no yield figures for a place that is not an option
    options = [metrics_at(db, lat, lon, c, DEFAULT_COUNT) for c in _class_ids(db, None)]
    out.metrics = max(options, key=lambda m: m.physics_cf)
    if cell is None:
        ref, dist = resource_service.find_nearest_reference(lat, lon)
        out.problems.append(
            f"On land or at the shoreline: uses the wind of the reference point {ref.name}, "
            f"{dist / 1000:.0f} km away, and land use is not checked."
        )
        return out
    out.depth_m, out.coast_km = cell["depth_m"], cell["coast_km"]
    out.cyclones = int(cell["cyclones"])
    scores, _, _ = _score_cells(
        db, "physics_cf", dict.fromkeys(_class_ids(db, None), DEFAULT_COUNT)
    )
    defaults = SuggestIn()
    blocked = study_grid.blockers(
        max_depth_m=defaults.max_depth_m, min_coast_km=defaults.min_coast_km, max_coast_km=None
    )
    suitable = scores[~np.any(list(blocked.values()), axis=0)]
    out.better_than_pct_of_suitable_cells = round(
        float((suitable < out.metrics.physics_cf).mean() * 100), 1
    )
    return out


def suggest_site_changes(db: Session, owner: User, site_id: uuid.UUID) -> SiteSuggestionsOut:
    """Options for an existing site (nothing is changed): other turbine classes at the same
    place, and better sea locations within 60 km with the same class and turbine count."""
    site = site_service.get_site(db, owner, site_id)
    current = metrics_of(db, site)
    lat, lon = site_service.point_lat_lon(site.center)
    n = current.n_turbines
    options: list[SiteOptionOut] = []
    for class_id in _class_ids(db, None):
        if class_id == current.turbine_class_id:
            continue
        m = metrics_at(db, lat, lon, class_id, n)
        options.append(
            SiteOptionOut(
                kind="turbine_class",
                label=f"Same place with {class_id} turbines",
                metrics=m,
                physics_aep_change_pct=_pct(m.physics_aep_mwh, current.physics_aep_mwh),
            )
        )
    nearby = study_grid.distance_km(lat, lon) <= SUGGEST_LOCATION_KM
    defaults = SuggestIn()
    found = study_grid.find_cells(
        _score_cells(db, "physics_cf", {current.turbine_class_id: n})[0],
        nearby,
        study_grid.blockers(
            max_depth_m=defaults.max_depth_m, min_coast_km=defaults.min_coast_km, max_coast_km=None
        ),
        limit=2,
        spacing_km=15,
    )
    for i in found.cells:
        cell = study_grid.load().row(i)
        m = metrics_at(db, cell["lat"], cell["lon"], current.turbine_class_id, n)
        if m.physics_cf <= current.physics_cf:
            continue
        options.append(
            SiteOptionOut(
                kind="location",
                label=f"Move to sea, {study_grid.describe(cell['lat'], cell['lon'])} "
                f"({cell['depth_m']:.0f} m deep)",
                metrics=m,
                physics_aep_change_pct=_pct(m.physics_aep_mwh, current.physics_aep_mwh),
                lat=cell["lat"],
                lon=cell["lon"],
                distance_km=round(distance_m(lat, lon, cell["lat"], cell["lon"]) / 1000.0, 1),
            )
        )
    options.sort(key=lambda o: -(o.physics_aep_change_pct or 0.0))
    return SiteSuggestionsOut(
        site_id=site.id,
        site_name=site.name,
        current=current,
        options=options[:6],
        disclaimer=DEMO_DISCLAIMER,
    )


# --- creating -----------------------------------------------------------------------------


def _check_limit(db: Session, owner: User) -> None:
    n = db.scalar(
        select(func.count())
        .select_from(Site)
        .where(Site.owner_id == owner.id, Site.origin == "assistant")
    )
    if (n or 0) >= MAX_ASSISTANT_SITES:
        raise DesignLimitError(
            f"You already have {MAX_ASSISTANT_SITES} assistant-made sites. Delete some first.",
            details={"limit": MAX_ASSISTANT_SITES},
        )


def _unique_name(db: Session, owner: User, base: str) -> str:
    base = " ".join(base.split())[:NAME_MAX] or "AI site"
    taken = {s.name for s in site_service.list_sites(db, owner)}
    if base not in taken:
        return base
    for i in range(2, 100):
        suffix = f" ({i})"
        name = base[: NAME_MAX - len(suffix)] + suffix
        if name not in taken:
            return name
    return base[: NAME_MAX - 9] + f" ({uuid.uuid4().hex[:5]})"


def _fit_radius(
    lat: float, lon: float, count: int, rotor_d: float, layout_dir: int, start: int
) -> tuple[int, int]:
    """The smallest radius from `start` (steps of 250 m) where all `count` turbines fit at the
    standard spacing (not `relaxed`); returns (radius, placed). Uses the same pure layout
    generator as the site service."""
    radius = max(RADIUS_MIN_M, min(start, RADIUS_MAX_M))
    while True:
        info = generate_layout(
            lat=lat,
            lon=lon,
            radius_m=radius,
            count=count,
            rotor_d_m=rotor_d,
            layout_dir_deg=layout_dir,
        ).info
        if (info.placed >= count and not info.relaxed) or radius >= RADIUS_MAX_M:
            return radius, info.placed
        radius = min(radius + 250, RADIUS_MAX_M)


def _create(
    db: Session,
    owner: User,
    *,
    name: str,
    lat: float,
    lon: float,
    model: str,
    count: int,
    radius: int | None,
    layout_dir: int | None,
    note: str,
    derived_from: list[uuid.UUID] | None = None,
) -> tuple[Site, list[str]]:
    _check_limit(db, owner)
    cls = site_service._turbine_class(db, model)
    wind = resource_service.get_resource_for_coords(lat, lon, site_id=uuid.uuid4())
    ref, dist = wind.matched_reference, wind.matched_reference.distance_m
    direction = round(wind.dominant_dir_deg) % 360 if layout_dir is None else layout_dir
    warnings = list(study_grid.problems_at(lat, lon))
    if radius is None:
        radius, placed = _fit_radius(lat, lon, count, cls.rotor_d_m, direction, 1000)
        if placed < count:
            warnings.append(
                f"Only {placed} of {count} turbines fit in the largest radius ({RADIUS_MAX_M} m)."
            )
    if dist > FAR_REFERENCE_M:
        warnings.append(
            f"The nearest wind reference point ({ref.name}) is {dist / 1000:.0f} km away; its "
            "wind numbers are used."
        )
    site = site_service.create_site(
        db,
        owner,
        SiteCreate(
            name=_unique_name(db, owner, name),
            lat=lat,
            lon=lon,
            radius=radius,
            count=count,
            model=cls.id,
            layout_dir=direction,
        ),
        origin="assistant",
        derived_from=derived_from,
        ai_note=note[:500],
    )
    placed = (site.layout_info or {}).get("placed", count)
    if placed < count and not any("fit" in w for w in warnings):
        warnings.append(f"Only {placed} of {count} turbines fit in the {site.radius_m} m radius.")
    nearby = _nearby_site_name(
        [s for s in site_service.list_sites(db, owner) if s.id != site.id], lat, lon
    )
    if nearby:
        warnings.append(f"Your site '{nearby}' is within {NEARBY_M / 1000:.0f} km of this one.")
    return site, warnings


def _result(
    db: Session,
    action: str,
    site: Site,
    warnings: list[str],
    note: str,
    compared_to: list[YieldMetricsOut] | None = None,
) -> DesignResultOut:
    return DesignResultOut(
        action=action,  # type: ignore[arg-type]
        site=site_service.site_out(site),
        metrics=metrics_of(db, site),
        compared_to=compared_to or [],
        warnings=warnings,
        note=note,
        disclaimer=DEMO_DISCLAIMER,
    )


def create_design_site(db: Session, owner: User, data: DesignSiteIn) -> DesignResultOut:
    place = study_grid.describe(data.lat, data.lon)
    note = data.note or f"Created by the assistant: {place}."
    site, warnings = _create(
        db,
        owner,
        name=data.name or f"AI {place} {data.model}",
        lat=data.lat,
        lon=data.lon,
        model=data.model,
        count=data.count,
        radius=data.radius,
        layout_dir=data.layout_dir,
        note=note,
    )
    return _result(db, "created", site, warnings, note)


def create_best_site(db: Session, owner: User, data: BestSiteIn) -> DesignResultOut:
    ranking = suggest_locations(db, owner, data)
    top = ranking.candidates[0]
    runner = ranking.candidates[1] if len(ranking.candidates) > 1 else None
    note = (
        f"Best of {ranking.search.cells_suitable} suitable sea cells "
        f"({ranking.search.cells_searched} checked) in: {ranking.region.label}. "
        f"{top.depth_m:.0f} m deep, {top.coast_km:.0f} km from the coast, {top.turbine_class_id} "
        f"turbines, {ranking.metric} {_score(top.metrics, ranking.metric):g}"
        + (
            f"; runner-up {runner.name} ({_score(runner.metrics, ranking.metric):g})."
            if runner
            else "."
        )
    )
    if ranking.sizing:
        note += (
            f" Sized to {top.suggested_count} turbines, {top.metrics.installed_capacity_mw:g} MW, "
            f"build cost about {top.estimated_capex_bdt:,.0f} BDT at "
            f"{ranking.sizing.capex_bdt_per_mw:,.0f} BDT per MW ({ranking.sizing.capex_label})."
        )
    site, warnings = _create(
        db,
        owner,
        name=data.name or f"AI best: {top.name}",
        lat=top.lat,
        lon=top.lon,
        model=top.turbine_class_id,
        count=top.suggested_count,
        radius=None,
        layout_dir=top.suggested_layout_dir,
        note=note,
    )
    if ranking.search.widened:
        warnings.insert(0, ranking.search.widened)
    return _result(db, "created", site, warnings, note)


def create_variant(
    db: Session, owner: User, source_id: uuid.UUID, data: VariantIn
) -> DesignResultOut:
    """A NEW site: a copy of `source_id` with the given changes. The source is untouched."""
    src = site_service.get_site(db, owner, source_id)
    src_lat, src_lon = site_service.point_lat_lon(src.center)
    changes = data.model_dump(exclude_none=True, exclude={"name", "note"})
    lat = data.lat if data.lat is not None else src_lat
    lon = data.lon if data.lon is not None else src_lon
    model = data.model or src.turbine_class_id
    count = data.count or src.turbine_count
    direction = data.layout_dir if data.layout_dir is not None else src.layout_dir_deg
    radius = data.radius
    if radius is None:
        if {"lat", "lon", "model", "count"} & changes.keys():
            cls = site_service._turbine_class(db, model)
            radius, _ = _fit_radius(lat, lon, count, cls.rotor_d_m, direction, src.radius_m)
        else:
            radius = src.radius_m
    described = ", ".join(f"{k}={v}" for k, v in changes.items()) or "no changes (a copy)"
    note = data.note or f"Variant of '{src.name}': {described}."
    site, warnings = _create(
        db,
        owner,
        name=data.name or f"{src.name} (AI variant)",
        lat=lat,
        lon=lon,
        model=model,
        count=count,
        radius=radius,
        layout_dir=direction,
        note=note,
        derived_from=[src.id],
    )
    if not changes:  # a pure copy keeps the source's exact turbine positions (dragged ones too)
        site = site_service.replace_turbines(db, owner, site.id, _turbine_items(src))
    return _result(db, "variant", site, warnings, note, [metrics_of(db, src)])


def _turbine_items(site: Site) -> list[TurbineIn]:
    items = []
    for t in site_service._ordered(site):
        t_lat, t_lon = site_service.point_lat_lon(t.position)
        items.append(TurbineIn(id=t.label, lat=t_lat, lon=t_lon, manual=t.manual))
    return items


def merge_sites(db: Session, owner: User, data: MergeIn) -> DesignResultOut:
    """A NEW site holding every turbine of the given sites at its exact position. The sources
    are kept. One turbine class for all (`model` is required when theirs differ)."""
    if len(set(data.site_ids)) != len(data.site_ids):
        raise FieldValidationError("siteIds", "The same site is listed twice.", "duplicate")
    sources = [site_service.get_site(db, owner, sid) for sid in data.site_ids]
    classes = sorted({s.turbine_class_id for s in sources})
    if data.model:
        model = site_service._turbine_class(db, data.model).id
    elif len(classes) == 1:
        model = classes[0]
    else:
        raise FieldValidationError(
            "model",
            f"The sites use different turbine classes ({', '.join(classes)}): choose one.",
            "classes_differ",
        )
    points: list[tuple[float, float, int]] = []  # lat, lon, source index
    for i, s in enumerate(sources):
        for t in site_service._ordered(s):
            t_lat, t_lon = site_service.point_lat_lon(t.position)
            points.append((t_lat, t_lon, i))
    if len(points) > COUNT_MAX:
        raise MergeError(
            f"The merged site would have {len(points)} turbines; the limit is {COUNT_MAX}.",
            details={"turbines": len(points), "limit": COUNT_MAX},
        )
    c_lat = sum(p[0] for p in points) / len(points)
    c_lon = sum(p[1] for p in points) / len(points)
    cls = site_service._turbine_class(db, model)
    reach = max(distance_m(c_lat, c_lon, p[0], p[1]) for p in points)
    radius = math.ceil((reach + KEEP_OUT_D * cls.rotor_d_m + 50) / 50) * 50
    if radius > RADIUS_MAX_M:
        raise MergeError(
            f"The sites are too far apart: the merged site would need a {radius} m radius "
            f"(limit {RADIUS_MAX_M} m).",
            details={"radius_needed_m": radius, "limit_m": RADIUS_MAX_M},
        )
    radius = max(radius, RADIUS_MIN_M)
    warnings: list[str] = []
    if len(classes) > 1:
        warnings.append(
            f"Positions were laid out for {', '.join(classes)}; all turbines are now {model}."
        )
    close = 0
    min_gap = CLOSE_PAIR_D * cls.rotor_d_m
    for a in range(len(points)):
        for b in range(a + 1, len(points)):
            pa, pb = points[a], points[b]
            if pa[2] != pb[2] and distance_m(pa[0], pa[1], pb[0], pb[1]) < min_gap:
                close += 1
    if close:
        warnings.append(
            f"{close} turbine pair(s) from different sites are closer than {CLOSE_PAIR_D:g} rotor "
            "diameters (the sites overlap)."
        )
    largest = max(sources, key=lambda s: len(s.turbines))
    names = " + ".join(s.name for s in sources)
    note = data.note or f"Merge of {names}; the original sites are kept."
    site, more = _create(
        db,
        owner,
        name=data.name
        or (
            f"AI merge: {names}"
            if len(names) <= NAME_MAX - 10
            else f"AI merge of {len(sources)} sites"
        ),
        lat=c_lat,
        lon=c_lon,
        model=model,
        count=len(points),
        radius=radius,
        layout_dir=largest.layout_dir_deg,
        note=note,
        derived_from=[s.id for s in sources],
    )
    items = [
        TurbineIn(id=f"T{i:02d}", lat=p[0], lon=p[1], manual=True)
        for i, p in enumerate(points, start=1)
    ]
    site = site_service.replace_turbines(db, owner, site.id, items)
    warnings += [w for w in more if "fit" not in w]
    return _result(db, "merged", site, warnings, note, [metrics_of(db, s) for s in sources])


# --- deleting (proposal + apply) ---------------------------------------------------------------


def _require_assistant_site(site: Site) -> None:
    if site.origin != "assistant":
        kind = "a sample (seeded)" if site.origin == "seed" else "your own"
        raise SiteProtectedError(
            f"'{site.name}' is {kind} site. The assistant only deletes sites it created; "
            "delete it yourself in the app if you want to.",
            details={"origin": site.origin},
        )


def propose_delete(db: Session, owner: User, site_id: uuid.UUID) -> ProposalOut:
    site = site_service.get_site(db, owner, site_id)
    _require_assistant_site(site)
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=PROPOSAL_MINUTES)
    token = jwt.encode(
        {
            "type": PROPOSAL_TYPE,
            "act": "delete_site",
            "sub": str(owner.id),
            "site": str(site.id),
            "iss": JWT_ISSUER,
            "aud": PROPOSAL_AUDIENCE,
            "iat": now,
            "exp": expires,
        },
        get_settings().jwt_secret.get_secret_value(),
        algorithm=JWT_ALGORITHM,
    )
    return ProposalOut(
        proposal_id=token,
        action="delete_site",
        site_id=site.id,
        site_name=site.name,
        expires_at=expires,
        message=f"Click Apply to delete '{site.name}'. Nothing is deleted until you do.",
    )


def apply_proposal(db: Session, owner: User, proposal_id: str) -> ApplyOut:
    try:
        claims = jwt.decode(
            proposal_id,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=PROPOSAL_AUDIENCE,
            options={"require": ["sub", "exp", "iat", "iss", "aud"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise ProposalError(
            "This proposal has expired. Ask the assistant again.", code="PROPOSAL_EXPIRED"
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise ProposalError("This proposal is not valid.") from exc
    if claims.get("type") != PROPOSAL_TYPE or claims.get("act") != "delete_site":
        raise ProposalError("This proposal is not valid.")
    if claims.get("sub") != str(owner.id):
        raise ProposalError("This proposal belongs to another user.", status_code=403)
    try:
        site_id = uuid.UUID(str(claims.get("site")))
    except ValueError as exc:
        raise ProposalError("This proposal is not valid.") from exc
    site = site_service.get_site(db, owner, site_id)
    _require_assistant_site(site)
    site_service.delete_site(db, owner, site_id)
    return ApplyOut(applied=True, action="delete_site", site_id=site_id)
