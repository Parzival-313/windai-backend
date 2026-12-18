"""Pydantic schemas for ranking Bangladesh screening reference sites (snake_case)."""

from typing import Literal

from pydantic import BaseModel

from app.schemas.ml import MLModelInfoOut, RangeCfOut
from app.schemas.resource import DEMO_DISCLAIMER

RankMetric = Literal[
    "physics_cf",
    "corrected_cf",
    "mean_ws_ms",
    "physics_aep_mwh",
    "corrected_aep_mwh",
]


class RankedSiteOut(BaseModel):
    rank: int
    code: str
    name: str
    state: str
    lat: float
    lon: float
    n_turbines: int
    turbine_class_id: str
    rated_power_kw: float
    mean_ws_ms: float
    weibull_a: float
    weibull_k: float
    air_density: float
    physics_aep_mwh: float
    physics_cf: float
    factor: float
    corrected_aep_mwh: float
    corrected_cf: float
    range_cf: RangeCfOut
    extrapolating: bool


class BangladeshRankingOut(BaseModel):
    count: int
    sort_by: RankMetric
    turbine_class_id: str
    rated_power_kw: float
    sites: list[RankedSiteOut]
    model: MLModelInfoOut
    caveat: str
    disclaimer: str = DEMO_DISCLAIMER
