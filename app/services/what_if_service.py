"""Non-mutating what-if turbine count and class simulation service (B2).

Computes baseline vs hypothetical physics and AI-corrected screening yield for an
owner-scoped site without modifying the persisted site or turbine layout.
Reusable across API routes, chat tools, and Shadman's MCP server.
"""

import uuid

from sqlalchemy.orm import Session

from app.core.errors import FieldValidationError
from app.models.user import User
from app.schemas.ml import SiteYieldMLOut
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import COUNT_MAX, COUNT_MIN
from app.schemas.what_if import (
    SiteWhatIfOut,
    WhatIfDeltaOut,
    WhatIfScenarioMetricsOut,
)
from app.services import ml_service, site_service


def _metrics_from_ml(yield_ml: SiteYieldMLOut) -> WhatIfScenarioMetricsOut:
    installed_capacity_mw = round(yield_ml.n_turbines * yield_ml.rated_power_kw / 1000.0, 3)
    return WhatIfScenarioMetricsOut(
        turbine_class_id=yield_ml.turbine_class_id,
        n_turbines=yield_ml.n_turbines,
        rated_power_kw=yield_ml.rated_power_kw,
        installed_capacity_mw=installed_capacity_mw,
        physics_aep_mwh=yield_ml.physics_aep_mwh,
        physics_cf=yield_ml.physics_cf,
        corrected_aep_mwh=yield_ml.corrected_aep_mwh,
        corrected_cf=yield_ml.corrected_cf,
        range_cf=yield_ml.range_cf,
    )


def _pct_change(baseline_val: float, scenario_val: float) -> float | None:
    if baseline_val == 0.0:
        return None
    return round((scenario_val - baseline_val) / baseline_val * 100.0, 2)


def simulate_site_what_if(
    db: Session,
    owner: User,
    site_id: uuid.UUID,
    *,
    count: int,
    turbine_class_id: str | None = None,
) -> SiteWhatIfOut:
    """Simulate a hypothetical turbine count (and optional turbine class) without DB writes."""
    if (
        not isinstance(count, int)
        or isinstance(count, bool)
        or not (COUNT_MIN <= count <= COUNT_MAX)
    ):
        raise FieldValidationError(
            "count",
            f"count must be between {COUNT_MIN} and {COUNT_MAX}.",
            "value_error",
        )

    site = site_service.get_site(db, owner, site_id)
    baseline_ml = ml_service.compute_site_yield_ml(db, site)
    scenario_ml = ml_service.compute_site_yield_ml(
        db,
        site,
        n_turbines_override=count,
        turbine_class_id_override=turbine_class_id,
    )

    baseline = _metrics_from_ml(baseline_ml)
    scenario = _metrics_from_ml(scenario_ml)
    delta = WhatIfDeltaOut(
        n_turbines=scenario.n_turbines - baseline.n_turbines,
        installed_capacity_mw=round(
            scenario.installed_capacity_mw - baseline.installed_capacity_mw, 3
        ),
        physics_aep_mwh=round(scenario.physics_aep_mwh - baseline.physics_aep_mwh, 1),
        corrected_aep_mwh=round(scenario.corrected_aep_mwh - baseline.corrected_aep_mwh, 1),
        physics_aep_pct_change=_pct_change(baseline.physics_aep_mwh, scenario.physics_aep_mwh),
        corrected_aep_pct_change=_pct_change(
            baseline.corrected_aep_mwh, scenario.corrected_aep_mwh
        ),
    )

    return SiteWhatIfOut(
        site_id=site.id,
        site_name=site.name,
        matched_reference=scenario_ml.matched_reference,
        mean_ws_ms=scenario_ml.mean_ws_ms,
        factor=scenario_ml.factor,
        extrapolating=scenario_ml.extrapolating,
        baseline=baseline,
        scenario=scenario,
        delta=delta,
        model=scenario_ml.model,
        caveat=scenario_ml.caveat,
        disclaimer=DEMO_DISCLAIMER,
    )
