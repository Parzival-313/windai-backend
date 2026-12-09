"""Pydantic schemas for non-mutating what-if turbine count simulation (snake_case)."""

import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.ml import MLModelInfoOut, RangeCfOut
from app.schemas.resource import DEMO_DISCLAIMER, MatchedReferenceOut
from app.schemas.sites import COUNT_MAX, COUNT_MIN


class WhatIfIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(
        ...,
        ge=COUNT_MIN,
        le=COUNT_MAX,
        description="Hypothetical turbine count (1-80).",
    )
    turbine_class_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description=(
            "Optional turbine class id override (defaults to the site's saved turbine class)."
        ),
    )


class WhatIfScenarioMetricsOut(BaseModel):
    turbine_class_id: str
    n_turbines: int
    rated_power_kw: float
    installed_capacity_mw: float
    physics_aep_mwh: float
    physics_cf: float
    corrected_aep_mwh: float
    corrected_cf: float
    range_cf: RangeCfOut


class WhatIfDeltaOut(BaseModel):
    n_turbines: int
    installed_capacity_mw: float
    physics_aep_mwh: float
    corrected_aep_mwh: float
    physics_aep_pct_change: float | None
    corrected_aep_pct_change: float | None


class SiteWhatIfOut(BaseModel):
    site_id: uuid.UUID
    site_name: str
    matched_reference: MatchedReferenceOut
    mean_ws_ms: float
    factor: float
    extrapolating: bool
    baseline: WhatIfScenarioMetricsOut
    scenario: WhatIfScenarioMetricsOut
    delta: WhatIfDeltaOut
    model: MLModelInfoOut
    caveat: str
    disclaimer: str = DEMO_DISCLAIMER
