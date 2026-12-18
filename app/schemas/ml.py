"""Pydantic schemas for ML-corrected screening energy yield responses (snake_case)."""

import uuid

from pydantic import BaseModel, ConfigDict

from app.schemas.resource import DEMO_DISCLAIMER, MatchedReferenceOut


class MLCorrectionArtifact(BaseModel):
    model_config = ConfigDict(frozen=True)

    model_type: str
    feature: str
    target: str
    intercept: float
    coefficient: float
    trained_on: int
    total_reference_sites: int
    loo_mae_cf: float
    physics_mae_cf: float
    training_ws_min_ms: float
    training_ws_max_ms: float
    caveat: str


class RangeCfOut(BaseModel):
    low: float
    high: float


class MLModelInfoOut(BaseModel):
    trained_on: int
    loo_mae_cf: float
    physics_mae_cf: float


class SiteYieldMLOut(BaseModel):
    site_id: uuid.UUID
    matched_reference: MatchedReferenceOut
    turbine_class_id: str
    n_turbines: int
    rated_power_kw: float
    mean_ws_ms: float
    physics_aep_mwh: float
    physics_cf: float
    factor: float
    corrected_aep_mwh: float
    corrected_cf: float
    range_cf: RangeCfOut
    extrapolating: bool
    model: MLModelInfoOut
    caveat: str
    disclaimer: str = DEMO_DISCLAIMER
