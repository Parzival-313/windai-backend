"""Site design: suggestions and assistant-made sites (`/api/v1/site-design`).

The assistant never edits or deletes a "user" or "seed" site. Every design action that
changes something CREATES a new site with `origin = "assistant"`; a delete of an assistant
site is only a signed proposal that the user applies.
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from app.schemas.base import CamelModel
from app.schemas.sites import (
    COUNT_MAX,
    COUNT_MIN,
    LAYOUT_DIR_MAX,
    RADIUS_MAX_M,
    RADIUS_MIN_M,
    SiteOut,
    _lat,
    _lon,
)
from app.services import study_grid

DesignMetric = Literal["physics_cf", "corrected_cf", "mean_ws_ms", "physics_aep_mwh"]
Priority = study_grid.Priority
DATA_NOTE = (
    "Searched every ~5 km sea cell of Bangladesh's waters (ERA5 wind 2000-2018 at 100 m, GEBCO "
    "2023 depth, IBTrACS cyclones, 2015 gazetted sea borders). Wind detail is about 28 km, so "
    "neighbouring cells differ in depth and distance more than in wind. "
)


class _In(CamelModel):
    model_config = ConfigDict(extra="forbid")


# --- metrics --------------------------------------------------------------------------


class YieldMetricsOut(CamelModel):
    turbine_class_id: str
    n_turbines: int
    installed_capacity_mw: float
    mean_ws_ms: float
    physics_aep_mwh: float = Field(description="Conservative physics screening estimate.")
    physics_cf: float
    corrected_aep_mwh: float = Field(description="AI upper-range scenario, not a prediction.")
    corrected_cf: float
    extrapolating: bool
    matched_reference: str = Field(description="Grid cell or reference point whose wind is used.")


# --- suggestions ----------------------------------------------------------------------


class RegionOut(CamelModel):
    code: str
    label: str
    south: float
    north: float
    west: float
    east: float


class CandidateOut(CamelModel):
    rank: int
    code: str = Field(description="Study-area grid cell, e.g. grid_21.475_91.425.")
    name: str = Field(description="Where it is, e.g. '38 km SW of Kutubdia'.")
    lat: float
    lon: float
    turbine_class_id: str
    turbine: str = Field(description="Its rated power and size, e.g. '6.2 MW, 162 m rotor'.")
    suggested_count: int
    suggested_layout_dir: int = Field(description="Dominant wind-from direction, degrees.")
    metrics: YieldMetricsOut
    depth_m: float = Field(description="Typical sea depth (GEBCO).")
    coast_km: float = Field(description="Distance to the nearest coast.")
    cyclones: int = Field(description="Hurricane-force storms within 100 km since 1980.")
    notes: list[str] = Field(default_factory=list, description="Cautions about this place.")
    estimated_capex_bdt: float | None = Field(
        None, description="Build cost at `sizing.capexBdtPerMw`; only with a MW or budget target."
    )
    existing_site_nearby: str | None = Field(
        None, description="Name of one of your sites within 3 km, if any."
    )


class SizingOut(CamelModel):
    """How a capacity or budget target became a turbine count (computed in code)."""

    target_mw: float | None = None
    budget_bdt: float | None = None
    capex_bdt_per_mw: float
    capex_label: str = Field(description="Where the build cost per MW comes from.")


class SearchOut(CamelModel):
    """What the search looked at, so an answer can say how a place was chosen."""

    cells_searched: int
    cells_suitable: int
    excluded: dict[str, int] = Field(
        description="Reason -> cells ruled out (a cell can have several reasons)."
    )
    priority: Priority
    strongest_wind_ms: float = Field(
        description="Highest mean wind at 100 m of all cells searched, suitable or not."
    )
    how_ranked: str
    widened: str | None = Field(None, description="Set when the search had to look farther away.")
    best_reference: str = Field(description="Best of the 10 reference points, to compare.")
    best_reference_cf: float


class LocationCheckOut(CamelModel):
    lat: float
    lon: float
    place: str
    at_sea: bool
    problems: list[str]
    depth_m: float | None = None
    coast_km: float | None = None
    cyclones: int | None = None
    metrics: YieldMetricsOut | None = Field(
        None, description="Best turbine class here, for `metrics.nTurbines` turbines."
    )
    better_than_pct_of_suitable_cells: float | None = Field(
        None, description="By conservative capacity factor, against the default search."
    )
    data_note: str = DATA_NOTE + study_grid.NOT_CHECKED
    disclaimer: str


class SuggestionsOut(CamelModel):
    region: RegionOut
    metric: DesignMetric
    search: SearchOut
    candidates: list[CandidateOut]
    sizing: SizingOut | None = None
    data_note: str = DATA_NOTE + study_grid.NOT_CHECKED
    disclaimer: str


class SiteOptionOut(CamelModel):
    kind: Literal["turbine_class", "location"]
    label: str
    metrics: YieldMetricsOut
    physics_aep_change_pct: float | None
    lat: float | None = None
    lon: float | None = None
    distance_km: float | None = None


class SiteSuggestionsOut(CamelModel):
    site_id: uuid.UUID
    site_name: str
    current: YieldMetricsOut
    options: list[SiteOptionOut]
    data_note: str = DATA_NOTE
    disclaimer: str


# --- requests ---------------------------------------------------------------------------


class DesignSiteIn(_In):
    """A new assistant site at a given place. Omitted fields are chosen for you: the layout
    direction from the local dominant wind, the radius so that every turbine fits."""

    name: str | None = Field(None, max_length=48)
    lat: float = _lat()
    lon: float = _lon()
    model: str = Field("g36", description="Turbine class id.")
    count: int = Field(20, ge=COUNT_MIN, le=COUNT_MAX)
    radius: int | None = Field(None, ge=RADIUS_MIN_M, le=RADIUS_MAX_M)
    layout_dir: int | None = Field(None, ge=0, le=LAYOUT_DIR_MAX)
    note: str | None = Field(None, max_length=500)


class SearchIn(_In):
    """Where and how to search. Shared by the suggestions and the best-site endpoints."""

    region: str = Field("bay_of_bengal", description="Region code from GET /site-design/regions.")
    near: str | None = Field(
        None, max_length=60, description="A coastal place or one of your sites; not with lat/lon."
    )
    lat: float | None = _lat(None)
    lon: float | None = _lon(None)
    within_km: float = Field(60, ge=5, le=400, description="Radius around near or lat/lon.")
    priority: Priority = "balanced"
    max_depth_m: float = Field(
        50, ge=10, le=1000, description="50 = foundations on the seabed; deeper needs floating."
    )
    min_depth_m: float = Field(5, ge=5, le=900, description="E.g. 50 for floating only.")
    min_coast_km: float = Field(5, ge=0, le=300)
    max_coast_km: float | None = Field(None, ge=5, le=400)


class SuggestIn(SearchIn):
    metric: DesignMetric | None = Field(
        None,
        description="Omitted = physics_cf, or physics_aep_mwh when only a budget is given.",
    )
    model: str | None = Field(None, description="Turbine class; omitted = the best class.")
    count: int | None = Field(None, ge=COUNT_MIN, le=COUNT_MAX)
    target_mw: float | None = Field(
        None, gt=0, allow_inf_nan=False, description="Installed capacity to reach (at least)."
    )
    budget_bdt: float | None = Field(
        None, gt=0, allow_inf_nan=False, description="Most the build may cost, in BDT."
    )
    capex_bdt_per_mw: float | None = Field(
        None,
        gt=0,
        le=2_000_000_000,
        allow_inf_nan=False,
        description="Build cost per MW; omitted = the illustrative default.",
    )
    limit: int = Field(5, ge=1, le=10, description="How many alternatives to return.")


class TryIn(_In):
    """The open search on /docs. Prices default to what the Cox's Bazar plant on land was paid."""

    target_mw: float = Field(100, ge=10, le=500)
    priority: Priority = "balanced"
    max_depth_m: float = Field(50, ge=10, le=50)
    capex_bdt_per_mw: float = Field(238_000_000, ge=50_000_000, le=1_000_000_000)
    tariff_bdt_per_mwh: float = Field(14_700, ge=1_000, le=60_000)


class TryPlantIn(_In):
    """A virtual wind plant on /docs: N turbines of one type at one place. Nothing is built."""

    lat: float = _lat()
    lon: float = _lon()
    model: Literal["g36", "g45", "g62"] = "g36"
    count: int = Field(30, ge=COUNT_MIN, le=COUNT_MAX)
    capex_bdt_per_mw: float = Field(238_000_000, ge=50_000_000, le=1_000_000_000)
    tariff_bdt_per_mwh: float = Field(14_700, ge=1_000, le=60_000)


class BestSiteIn(SuggestIn):
    limit: int = Field(3, ge=1, le=10, description="How many alternatives to compare.")
    name: str | None = Field(None, max_length=48)


class VariantIn(_In):
    """A NEW site copied from an existing one with these changes (the source is untouched)."""

    name: str | None = Field(None, max_length=48)
    lat: float | None = _lat(None)
    lon: float | None = _lon(None)
    model: str | None = None
    count: int | None = Field(None, ge=COUNT_MIN, le=COUNT_MAX)
    radius: int | None = Field(None, ge=RADIUS_MIN_M, le=RADIUS_MAX_M)
    layout_dir: int | None = Field(None, ge=0, le=LAYOUT_DIR_MAX)
    note: str | None = Field(None, max_length=500)


class MergeIn(_In):
    site_ids: list[uuid.UUID] = Field(min_length=2, max_length=5)
    name: str | None = Field(None, max_length=48)
    model: str | None = Field(None, description="Needed only when the sites' classes differ.")
    note: str | None = Field(None, max_length=500)


class ApplyProposalIn(_In):
    proposal_id: str = Field(description="The signed id from a delete proposal.")


# --- results ----------------------------------------------------------------------------


class DesignResultOut(CamelModel):
    action: Literal["created", "variant", "merged"]
    site: SiteOut
    metrics: YieldMetricsOut
    compared_to: list[YieldMetricsOut] = Field(
        default_factory=list, description="The source site(s), for a variant or a merge."
    )
    warnings: list[str] = Field(default_factory=list)
    note: str
    disclaimer: str


class ProposalOut(CamelModel):
    proposal_id: str
    action: Literal["delete_site"]
    site_id: uuid.UUID
    site_name: str
    expires_at: datetime
    message: str


class ApplyOut(CamelModel):
    applied: bool
    action: Literal["delete_site"]
    site_id: uuid.UUID
