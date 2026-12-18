"""Pydantic schemas for reference sites and site wind resource responses (snake_case)."""

import uuid

from pydantic import BaseModel

DEMO_DISCLAIMER = "demo screening data, not bankable"


class QuarterlyMeanWs(BaseModel):
    q1: float
    q2: float
    q3: float
    q4: float


class ReferenceSiteOut(BaseModel):
    code: str
    name: str
    state: str
    is_labelled: bool
    lat: float
    lon: float
    plant_capacity_mw: float
    n_turbines: int
    hub_height_m: float
    rated_power_kw: float
    weibull_a: float
    weibull_k: float
    mean_ws_ms: float
    dominant_dir_deg: float
    quarterly_mean_ws: QuarterlyMeanWs
    monthly_std_ms: float
    air_density: float
    density_tier: int
    physics_aep_mwh: float
    physics_cf: float
    actual_aep_mwh: float | None
    actual_cf: float | None
    correction_factor: float | None
    source: str


class ReferenceSiteListOut(BaseModel):
    count: int
    sites: list[ReferenceSiteOut]
    disclaimer: str = DEMO_DISCLAIMER


class MatchedReferenceOut(BaseModel):
    code: str
    name: str
    state: str
    distance_m: float


class SiteResourceOut(BaseModel):
    site_id: uuid.UUID
    matched_reference: MatchedReferenceOut
    weibull_a: float
    weibull_k: float
    mean_ws_ms: float
    dominant_dir_deg: float
    quarterly_mean_ws: QuarterlyMeanWs
    monthly_std_ms: float
    air_density: float
    disclaimer: str = DEMO_DISCLAIMER
