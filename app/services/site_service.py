"""Sites and turbine layouts: create, edit, regenerate, drag, delete.

The rules for when the layout is regenerated follow the frontend's `Store.updateSite`:

- centre moved (`lat`/`lon` changed)           -> all turbines cleared, fresh layout
- `radius`, `count`, `model` or `layoutDir` changed -> regenerated, dragged turbines kept
- `name`, `color`, `layoutAligned`              -> saved, layout untouched

One difference on purpose: the backend regenerates only when a value really changes, so a
client that PATCHes the whole object back does not wipe the user's dragged turbines.

Every query filters on `owner_id`; another user's site is reported as not found (404),
not forbidden, so ids of other users' sites are not revealed.
"""

import uuid
from datetime import UTC, datetime

from geoalchemy2 import WKBElement, WKTElement
from geoalchemy2.shape import to_shape
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import FieldValidationError, NotFoundError
from app.models.site import Site, Turbine
from app.models.turbine_class import TurbineClass
from app.models.user import User
from app.physics.layout import LayoutTurbine, generate_layout, is_outside, label_sort_key
from app.schemas.sites import (
    LayoutInfoOut,
    SiteCreate,
    SiteOut,
    SitePatch,
    TurbineIn,
    TurbineOut,
    WarningOut,
)

# Study region (design §1, frontend `REGION`). Outside it a site still works: warning only.
STUDY_REGION = {"west": 89.0, "east": 93.0, "south": 15.5, "north": 23.0}

# Map colours (frontend `SITE_COLORS`), assigned in turn by how many sites the user has.
SITE_COLORS = ("#36cfc0", "#f2b350", "#7aa2ff", "#ff7a90", "#a3e635", "#c084fc")

# Bangladesh seed defaults (10 BD rows from app/data/reference_sites.json).
BD_SEED_MODEL = "g36"
BD_SEED_RADIUS_M = 3000
BD_SITE_NAMES: dict[str, str] = {
    "bob_north": "Bay of Bengal North",
    "chittagong_coast": "Chittagong Coast",
    "cox_bazar": "Cox's Bazar",
    "feni_coastal": "Feni Coastal",
    "hatiya_island": "Hatiya Island",
    "kutubdia_island": "Kutubdia Island",
    "sandwip_offshore": "Sandwip Offshore",
    "sirajganj": "Sirajganj",
    "st_martins": "St. Martin's Island",
    "teknaf": "Teknaf",
}


# --- points ---------------------------------------------------------------------------


def make_point(lat: float, lon: float) -> WKTElement:
    """lat/lon -> PostGIS point. WKT is longitude first. `repr` prints the shortest decimal
    that turns back into the same float, so the value is stored without rounding."""
    return WKTElement(f"POINT({lon!r} {lat!r})", srid=4326)


def point_lat_lon(value: WKBElement | WKTElement) -> tuple[float, float]:
    p = to_shape(value)
    return p.y, p.x


def in_study_region(lat: float, lon: float) -> bool:
    r = STUDY_REGION
    return r["south"] <= lat <= r["north"] and r["west"] <= lon <= r["east"]


# --- serialisation ----------------------------------------------------------------------


def _ordered(site: Site) -> list[Turbine]:
    return sorted(site.turbines, key=lambda t: label_sort_key(t.label))


def turbine_out(site: Site, t: Turbine) -> TurbineOut:
    c_lat, c_lon = point_lat_lon(site.center)
    lat, lon = point_lat_lon(t.position)
    return TurbineOut(
        id=t.label,
        lat=lat,
        lon=lon,
        manual=t.manual,
        outside=is_outside(c_lat, c_lon, site.radius_m, lat, lon),
    )


def turbines_out(site: Site) -> list[TurbineOut]:
    return [turbine_out(site, t) for t in _ordered(site)]


def site_out(site: Site) -> SiteOut:
    lat, lon = point_lat_lon(site.center)
    warnings = []
    if not in_study_region(lat, lon):
        warnings.append(
            WarningOut(
                code="OUTSIDE_STUDY_REGION",
                message="This location is outside the AEOLUS study region "
                "(89–93°E, 15.5–23°N). It is still supported.",
            )
        )
    return SiteOut(
        id=site.id,
        name=site.name,
        lat=lat,
        lon=lon,
        radius=site.radius_m,
        count=site.turbine_count,
        model=site.turbine_class_id,
        layout_dir=site.layout_dir_deg,
        layout_aligned=site.layout_aligned,
        color=site.color,
        layout_info=LayoutInfoOut.model_validate(site.layout_info),
        turbines=turbines_out(site),
        warnings=warnings,
        origin=site.origin or "user",
        derived_from=[uuid.UUID(x) for x in (site.derived_from or [])],
        ai_note=site.ai_note,
        created_at=site.created_at,
        updated_at=site.updated_at,
    )


# --- lookups ----------------------------------------------------------------------------


def _turbine_class(db: Session, class_id: str) -> TurbineClass:
    cls = db.get(TurbineClass, class_id)
    if cls is None:
        raise FieldValidationError(
            "model", f"Unknown turbine class '{class_id}'.", "unknown_turbine_class"
        )
    return cls


def list_sites(db: Session, owner: User) -> list[Site]:
    stmt = (
        select(Site)
        .where(Site.owner_id == owner.id)
        .options(selectinload(Site.turbines))  # one extra query for all turbines, not N
        .order_by(Site.created_at, Site.id)
    )
    return list(db.scalars(stmt))


def get_site(db: Session, owner: User, site_id: uuid.UUID) -> Site:
    site = db.scalar(select(Site).where(Site.id == site_id, Site.owner_id == owner.id))
    if site is None:
        raise NotFoundError(
            f"Site '{site_id}' does not exist.", code="SITE_NOT_FOUND", details={"id": str(site_id)}
        )
    return site


def _get_turbine(site: Site, label: str) -> Turbine:
    for t in site.turbines:
        if t.label == label:
            return t
    raise NotFoundError(
        f"Turbine '{label}' does not exist in this site.",
        code="TURBINE_NOT_FOUND",
        details={"id": label},
    )


# --- layout -----------------------------------------------------------------------------


def _replace_turbines(db: Session, site: Site, turbines: list[Turbine]) -> None:
    # Delete first and flush: SQLAlchemy would otherwise INSERT the new rows before
    # DELETEing the old ones and hit the UNIQUE(site_id, label) constraint.
    site.turbines.clear()
    db.flush()
    site.turbines.extend(turbines)


def _regenerate(db: Session, site: Site, cls: TurbineClass, *, keep_manual: bool) -> None:
    lat, lon = point_lat_lon(site.center)
    existing = []
    for t in _ordered(site):
        t_lat, t_lon = point_lat_lon(t.position)
        existing.append(LayoutTurbine(label=t.label, lat=t_lat, lon=t_lon, manual=t.manual))
    layout = generate_layout(
        lat=lat,
        lon=lon,
        radius_m=site.radius_m,
        count=site.turbine_count,
        rotor_d_m=cls.rotor_d_m,
        layout_dir_deg=site.layout_dir_deg,
        existing=existing,
        keep_manual=keep_manual,
    )
    _replace_turbines(
        db,
        site,
        [
            Turbine(label=t.label, position=make_point(t.lat, t.lon), manual=t.manual)
            for t in layout.turbines
        ],
    )
    site.layout_info = layout.info.as_dict()


def _touch(site: Site) -> None:
    site.updated_at = datetime.now(UTC)


def _commit(db: Session, site: Site) -> Site:
    db.commit()
    db.refresh(site)  # reload server-side values (points come back as WKB)
    return site


# --- commands ---------------------------------------------------------------------------


def create_site(
    db: Session,
    owner: User,
    data: SiteCreate,
    *,
    origin: str = "user",
    derived_from: list[uuid.UUID] | None = None,
    ai_note: str | None = None,
) -> Site:
    cls = _turbine_class(db, data.model)
    existing = db.scalar(select(func.count()).select_from(Site).where(Site.owner_id == owner.id))
    site = Site(
        owner_id=owner.id,
        name=data.name,
        center=make_point(data.lat, data.lon),
        radius_m=data.radius,
        turbine_count=data.count,
        turbine_class_id=cls.id,
        layout_dir_deg=data.layout_dir,
        layout_aligned=False,
        color=SITE_COLORS[(existing or 0) % len(SITE_COLORS)],
        layout_info={},
        origin=origin,
        derived_from=[str(x) for x in derived_from] if derived_from else None,
        ai_note=ai_note,
    )
    db.add(site)
    _regenerate(db, site, cls, keep_manual=False)
    return _commit(db, site)


def update_site(db: Session, owner: User, site_id: uuid.UUID, patch: SitePatch) -> Site:
    site = get_site(db, owner, site_id)
    sent = patch.model_fields_set
    old_lat, old_lon = point_lat_lon(site.center)
    new_lat = patch.lat if "lat" in sent else old_lat
    new_lon = patch.lon if "lon" in sent else old_lon
    moved = (new_lat, new_lon) != (old_lat, old_lon)

    cls = _turbine_class(db, patch.model) if "model" in sent else None
    reshaped = (
        ("radius" in sent and patch.radius != site.radius_m)
        or ("count" in sent and patch.count != site.turbine_count)
        or ("model" in sent and patch.model != site.turbine_class_id)
        or ("layout_dir" in sent and patch.layout_dir != site.layout_dir_deg)
    )

    if "name" in sent:
        site.name = patch.name
    if "color" in sent:
        site.color = patch.color
    if "radius" in sent:
        site.radius_m = patch.radius
    if "count" in sent:
        site.turbine_count = patch.count
    if cls is not None:
        site.turbine_class_id = cls.id
    if "layout_dir" in sent and patch.layout_dir != site.layout_dir_deg:
        site.layout_dir_deg = patch.layout_dir
        # Moving the direction slider un-aligns the site (frontend #fDir handler) unless the
        # client says otherwise in the same request.
        if "layout_aligned" not in sent:
            site.layout_aligned = False
    if "layout_aligned" in sent:
        site.layout_aligned = patch.layout_aligned
    if moved:
        site.center = make_point(new_lat, new_lon)

    if moved or reshaped:
        db.flush()
        _regenerate(
            db, site, cls or _turbine_class(db, site.turbine_class_id), keep_manual=not moved
        )
    _touch(site)
    return _commit(db, site)


def delete_site(db: Session, owner: User, site_id: uuid.UUID) -> None:
    site = get_site(db, owner, site_id)
    db.delete(site)  # turbines go with it (ON DELETE CASCADE)
    db.commit()


def regenerate_layout(db: Session, owner: User, site_id: uuid.UUID, *, keep_manual: bool) -> Site:
    site = get_site(db, owner, site_id)
    _regenerate(db, site, _turbine_class(db, site.turbine_class_id), keep_manual=keep_manual)
    _touch(site)
    return _commit(db, site)


def replace_turbines(db: Session, owner: User, site_id: uuid.UUID, items: list[TurbineIn]) -> Site:
    site = get_site(db, owner, site_id)
    seen: set[str] = set()
    for index, item in enumerate(items):
        if item.id in seen:
            raise FieldValidationError(
                f"{index}.id", f"Duplicate turbine id '{item.id}'.", "duplicate_turbine_id"
            )
        seen.add(item.id)
    _replace_turbines(
        db,
        site,
        [
            Turbine(label=i.id, position=make_point(i.lat, i.lon), manual=i.manual)
            for i in sorted(items, key=lambda i: label_sort_key(i.id))
        ],
    )
    # `count` (the requested number) is unchanged; `placed` is what the site now has.
    site.layout_info = {**site.layout_info, "placed": len(items)}
    _touch(site)
    return _commit(db, site)


def move_turbine(
    db: Session, owner: User, site_id: uuid.UUID, label: str, lat: float, lon: float
) -> tuple[Site, Turbine]:
    """A drag in the browser: new position, `manual = true`."""
    site = get_site(db, owner, site_id)
    turbine = _get_turbine(site, label)
    turbine.position = make_point(lat, lon)
    turbine.manual = True
    _touch(site)
    _commit(db, site)
    db.refresh(turbine)
    return site, turbine


def seed_bd_sites(db: Session, owner: User) -> list[tuple[Site, bool]]:
    """Seed the 10 Bangladesh reference sites idempotently. Returns [(site, created), ...]."""
    from app.services.resource_service import list_reference_sites

    existing_by_name = {
        s.name: s for s in db.scalars(select(Site).where(Site.owner_id == owner.id))
    }
    results: list[tuple[Site, bool]] = []
    for ref in list_reference_sites(state="BD"):
        name = BD_SITE_NAMES.get(ref.code, ref.name)
        existing = existing_by_name.get(name)
        if existing is not None:
            results.append((existing, False))
            continue
        site = create_site(
            db,
            owner,
            SiteCreate(
                name=name,
                lat=ref.lat,
                lon=ref.lon,
                radius=BD_SEED_RADIUS_M,
                count=ref.n_turbines,
                model=BD_SEED_MODEL,
                layout_dir=round(ref.dominant_dir_deg) % 360,
            ),
            origin="seed",
        )
        existing_by_name[name] = site
        results.append((site, True))
    return results
