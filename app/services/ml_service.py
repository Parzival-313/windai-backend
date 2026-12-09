"""Pure-Python ML correction service for screening-level energy yield.

Loads ``app/data/ml_correction.json`` once per process via ``@lru_cache`` and applies
the log-linear OLS correction factor learned from 30 US wind farms without any heavy
ML runtime dependencies (no scikit-learn, pandas, or torch).
"""

import json
import math
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.site import Site
from app.models.user import User
from app.physics import aep
from app.schemas.ml import (
    MLCorrectionArtifact,
    MLModelInfoOut,
    RangeCfOut,
    SiteYieldMLOut,
)
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import resource_service, site_service, turbine_service

ML_CORRECTION_PATH = Path(__file__).resolve().parents[1] / "data" / "ml_correction.json"


@lru_cache(maxsize=1)
def load_ml_correction() -> MLCorrectionArtifact:
    """Load and validate the ML correction model artifact from disk once per process."""
    raw = json.loads(ML_CORRECTION_PATH.read_text(encoding="utf-8"))
    return MLCorrectionArtifact.model_validate(raw)


@dataclass(frozen=True)
class MLCorrectionPrediction:
    """Pure-Python ML correction result for a given physics CF and mean wind speed."""

    physics_cf: float
    factor: float
    corrected_cf: float
    range_cf_low: float
    range_cf_high: float
    extrapolating: bool
    artifact: MLCorrectionArtifact


def predict_ml_correction(
    *,
    physics_cf: float,
    mean_ws_ms: float,
    artifact: MLCorrectionArtifact | None = None,
) -> MLCorrectionPrediction:
    """Apply the log-linear OLS correction factor to `physics_cf` using `mean_ws_ms`."""
    if not (math.isfinite(physics_cf) and physics_cf >= 0.0):
        raise ValueError("physics_cf must be a non-negative finite number")
    if not (math.isfinite(mean_ws_ms) and mean_ws_ms >= 0.0):
        raise ValueError("mean_ws_ms must be a non-negative finite number")

    model = artifact if artifact is not None else load_ml_correction()
    factor = math.exp(model.intercept + model.coefficient * mean_ws_ms)
    corrected_cf = min(1.0, max(0.0, physics_cf * factor))
    range_cf_low = max(0.0, corrected_cf - model.loo_mae_cf)
    range_cf_high = min(1.0, corrected_cf + model.loo_mae_cf)
    extrapolating = (
        mean_ws_ms < model.training_ws_min_ms or mean_ws_ms > model.training_ws_max_ms
    )
    return MLCorrectionPrediction(
        physics_cf=physics_cf,
        factor=factor,
        corrected_cf=corrected_cf,
        range_cf_low=range_cf_low,
        range_cf_high=range_cf_high,
        extrapolating=extrapolating,
        artifact=model,
    )


def compute_site_yield_ml(
    db: Session,
    site: Site,
    *,
    n_turbines_override: int | None = None,
    turbine_class_id_override: str | None = None,
) -> SiteYieldMLOut:
    """Compute both physics and ML-corrected screening yield for a persisted `Site`."""
    lat, lon = site_service.point_lat_lon(site.center)
    resource = resource_service.get_resource_for_coords(lat, lon, site_id=site.id)
    class_id = turbine_class_id_override or site.turbine_class_id
    cls = turbine_service.get_class(db, class_id)
    n_turbines = len(site.turbines) if n_turbines_override is None else n_turbines_override

    phys = aep.compute_physics_yield(
        n_turbines=n_turbines,
        curve=cls,
        weibull_a=resource.weibull_a,
        weibull_k=resource.weibull_k,
        air_density=resource.air_density,
    )
    pred = predict_ml_correction(
        physics_cf=phys.physics_cf,
        mean_ws_ms=resource.mean_ws_ms,
    )
    corrected_aep_mwh = (
        phys.n_turbines * phys.rated_power_kw * pred.corrected_cf * aep.HOURS_PER_YEAR / 1000.0
    )

    return SiteYieldMLOut(
        site_id=site.id,
        matched_reference=resource.matched_reference,
        turbine_class_id=cls.id,
        n_turbines=phys.n_turbines,
        rated_power_kw=phys.rated_power_kw,
        mean_ws_ms=resource.mean_ws_ms,
        physics_aep_mwh=round(phys.physics_aep_mwh, 1),
        physics_cf=round(phys.physics_cf, 6),
        factor=round(pred.factor, 6),
        corrected_aep_mwh=round(corrected_aep_mwh, 1),
        corrected_cf=round(pred.corrected_cf, 6),
        range_cf=RangeCfOut(
            low=round(pred.range_cf_low, 6),
            high=round(pred.range_cf_high, 6),
        ),
        extrapolating=pred.extrapolating,
        model=MLModelInfoOut(
            trained_on=pred.artifact.trained_on,
            loo_mae_cf=pred.artifact.loo_mae_cf,
            physics_mae_cf=pred.artifact.physics_mae_cf,
        ),
        caveat=pred.artifact.caveat,
        disclaimer=DEMO_DISCLAIMER,
    )


def get_site_yield_ml(db: Session, owner: User, site_id: uuid.UUID) -> SiteYieldMLOut:
    """Fetch an owner-scoped site and return its physics + ML-corrected screening yield."""
    site = site_service.get_site(db, owner, site_id)
    return compute_site_yield_ml(db, site)
