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

DesignMetric = Literal["physics_cf", "corrected_cf", "mean_ws_ms", "physics_aep_mwh"]
DATA_NOTE = (
    "Candidate locations are the AEOLUS reference points; any location takes the wind of its "
    "nearest reference point (there is no gridded wind map), so a site moved a few km has the "
    "same wind numbers."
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
    corrected_aep_mwh: float = Field(description="ML upper-range scenario, not a prediction.")
    corrected_cf: float
    extrapolating: bool
    matched_reference: str = Field(description="Reference point whose wind is used.")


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
    code: str = Field(description="Reference point code, e.g. hatiya_island.")
    name: str
    lat: float
    lon: float
    turbine_class_id: str
    suggested_count: int
    suggested_layout_dir: int = Field(description="Dominant wind-from direction, degrees.")
    metrics: YieldMetricsOut
    existing_site_nearby: str | None = Field(
        None, description="Name of one of your sites within 3 km, if any."
    )


class SuggestionsOut(CamelModel):
    region: RegionOut
    metric: DesignMetric
    candidates: list[CandidateOut]
    data_note: str = DATA_NOTE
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


class BestSiteIn(_In):
    region: str = Field("bay_of_bengal", description="Region code from GET /site-design/regions.")
    metric: DesignMetric = "physics_cf"
    model: str | None = Field(None, description="Turbine class; omitted = the best class.")
    count: int | None = Field(None, ge=COUNT_MIN, le=COUNT_MAX)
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
