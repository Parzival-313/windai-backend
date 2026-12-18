"""Site design: location and change suggestions, and assistant-made sites.

Rules (the user's, 2026-12-18):
- The assistant never edits an existing site. "Edit" creates a NEW site (a variant) and a merge
  creates a NEW combined site; the sources, and the seeded sample sites, stay untouched.
- New sites are created at once, marked `origin = "assistant"` (creating harms nothing).
- Deleting is only a signed proposal, only for an assistant site, applied by the user.

Wind data: every location takes the wind of its nearest reference point (there is no gridded
wind map), so "the best site in a region" is the best reference point in it. Every number comes
from the same physics and ML services as the rest of the API.

Used by the REST router, the chat tools, the agent ToolBox and the MCP server.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, FieldValidationError
from app.core.security import JWT_ALGORITHM, JWT_ISSUER
from app.models.site import Site
from app.models.user import User
from app.physics.geo import distance_m
from app.physics.layout import KEEP_OUT_D, generate_layout
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.site_design import (
    ApplyOut,
    BestSiteIn,
    CandidateOut,
    DesignMetric,
    DesignResultOut,
    DesignSiteIn,
    MergeIn,
    ProposalOut,
    RegionOut,
    SiteOptionOut,
    SiteSuggestionsOut,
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
from app.services import ml_service, resource_service, site_service, turbine_service

# Named regions (south, north, west, east). "bay_of_bengal" is Bangladesh's coast and
# offshore reference points, i.e. every BD point except inland Sirajganj.
REGIONS: dict[str, tuple[str, float, float, float, float]] = {
    "bay_of_bengal": ("Bay of Bengal coast and offshore (Bangladesh)", 20.0, 23.3, 90.2, 92.7),
    "chittagong_coast": ("Chittagong to Cox's Bazar coast", 21.2, 23.0, 91.5, 92.2),
    "southern_tip": ("Teknaf and St. Martin's Island", 20.4, 21.2, 92.0, 92.5),
    "bangladesh": ("All of Bangladesh", 20.3, 26.7, 88.0, 92.7),
}
DEFAULT_REGION = "bay_of_bengal"
MAX_ASSISTANT_SITES = 50  # per user: a runaway tool loop cannot flood the map
NEARBY_M = 3000.0
SUGGEST_LOCATION_RADIUS_M = 60_000.0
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


def suggest_locations(
    db: Session,
    owner: User,
    *,
    region: str = DEFAULT_REGION,
    metric: DesignMetric = "physics_cf",
    model: str | None = None,
    count: int | None = None,
    limit: int = 5,
) -> SuggestionsOut:
    """Rank the reference points of `region` (best turbine class each, unless `model`)."""
    reg = _region(region)
    classes = _class_ids(db, model)
    refs = [
        r
        for r in resource_service.list_reference_sites()
        if reg.south <= r.lat <= reg.north and reg.west <= r.lon <= reg.east
    ]
    if not refs:
        raise FieldValidationError("region", f"No reference points in '{reg.code}'.", "empty")
    own = site_service.list_sites(db, owner)
    scored: list[tuple[float, float, CandidateOut]] = []
    for ref in refs:
        n = count or ref.n_turbines
        best: YieldMetricsOut | None = None
        for class_id in classes:
            m = metrics_at(db, ref.lat, ref.lon, class_id, n)
            if best is None or _score(m, metric) > _score(best, metric):
                best = m
        assert best is not None
        cand = CandidateOut(
            rank=0,
            code=ref.code,
            name=site_service.BD_SITE_NAMES.get(ref.code, ref.name),
            lat=ref.lat,
            lon=ref.lon,
            turbine_class_id=best.turbine_class_id,
            suggested_count=n,
            suggested_layout_dir=round(ref.dominant_dir_deg) % 360,
            metrics=best,
            existing_site_nearby=_nearby_site_name(own, ref.lat, ref.lon),
        )
        scored.append((_score(best, metric), best.physics_cf, cand))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2].code))
    candidates = [c for _, _, c in scored[: max(1, min(limit, 10))]]
    for i, c in enumerate(candidates, start=1):
        c.rank = i
    return SuggestionsOut(
        region=reg, metric=metric, candidates=candidates, disclaimer=DEMO_DISCLAIMER
    )


def suggest_site_changes(db: Session, owner: User, site_id: uuid.UUID) -> SiteSuggestionsOut:
    """Options for an existing site (nothing is changed): other turbine classes at the same
    place, and better reference points within 60 km with the same class and turbine count."""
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
    for ref in resource_service.list_reference_sites():
        if ref.code == current.matched_reference:
            continue
        d = distance_m(lat, lon, ref.lat, ref.lon)
        if d > SUGGEST_LOCATION_RADIUS_M:
            continue
        m = metrics_at(db, ref.lat, ref.lon, current.turbine_class_id, n)
        if m.physics_cf <= current.physics_cf:
            continue
        options.append(
            SiteOptionOut(
                kind="location",
                label=f"Move to {site_service.BD_SITE_NAMES.get(ref.code, ref.name)}",
                metrics=m,
                physics_aep_change_pct=_pct(m.physics_aep_mwh, current.physics_aep_mwh),
                lat=ref.lat,
                lon=ref.lon,
                distance_km=round(d / 1000.0, 1),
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
    ref, dist = resource_service.find_nearest_reference(lat, lon)
    direction = round(ref.dominant_dir_deg) % 360 if layout_dir is None else layout_dir
    warnings: list[str] = []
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
    ref, _ = resource_service.find_nearest_reference(data.lat, data.lon)
    ref_name = site_service.BD_SITE_NAMES.get(ref.code, ref.name)
    note = data.note or f"Created by the assistant near {ref_name}."
    site, warnings = _create(
        db,
        owner,
        name=data.name or f"AI {ref_name} {data.model}",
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
    ranking = suggest_locations(
        db,
        owner,
        region=data.region,
        metric=data.metric,
        model=data.model,
        count=data.count,
        limit=3,
    )
    top = ranking.candidates[0]
    runner = ranking.candidates[1] if len(ranking.candidates) > 1 else None
    note = (
        f"Best of the reference points in {ranking.region.label} by {data.metric} "
        f"({_score(top.metrics, data.metric)}) with {top.turbine_class_id} turbines"
        + (f"; runner-up {runner.name} ({_score(runner.metrics, data.metric)})." if runner else ".")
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
