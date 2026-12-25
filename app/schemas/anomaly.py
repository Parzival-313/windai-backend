"""Schemas for the simulated turbine anomaly lab (snake_case, like the other screening routes)."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.resource import DEMO_DISCLAIMER

AnomalyScenario = Literal["baseline", "spike", "drift", "dropout"]

SIMULATION_NOTICE = (
    "SIMULATED data. AEOLUS generates this power series from the site's reference wind "
    "resource and injects labelled faults; it is not real SCADA telemetry and the result is "
    "not a fault diagnosis of any real turbine."
)


class AnomalyLabIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: AnomalyScenario = Field(
        default="spike",
        description="Fault injected into the simulated series: baseline (none), spike, drift "
        "(gradual under-performance) or dropout (stuck at zero).",
    )
    hours: int = Field(default=168, ge=48, le=720, description="Length of the series, in hours.")
    seed: int = Field(default=42, ge=0, le=2**31 - 1, description="Seed: same seed, same series.")
    threshold: float = Field(
        default=3.5, gt=0.0, le=20.0, description="Modified z-score cut-off of the detector."
    )


class AnomalyPointOut(BaseModel):
    hour: int
    wind_speed_ms: float
    expected_power_kw: float
    measured_power_kw: float
    residual_kw: float
    z_score: float | None
    flagged: bool
    injected: bool


class AnomalyDetectorOut(BaseModel):
    name: str
    threshold: float
    median_residual_kw: float
    mad_kw: float
    status: Literal["ok", "degenerate"]
    note: str | None = None


class AnomalySummaryOut(BaseModel):
    flagged_count: int
    injected_count: int
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float | None
    recall: float | None


class AnomalyLabOut(BaseModel):
    site_id: uuid.UUID
    simulated: Literal[True] = True
    notice: str = SIMULATION_NOTICE
    scenario: AnomalyScenario
    seed: int
    hours: int
    turbine_class_id: str
    rated_power_kw: float
    reference_mean_ws_ms: float
    detector: AnomalyDetectorOut
    summary: AnomalySummaryOut
    flagged_hours: list[int]
    injected_hours: list[int]
    series: list[AnomalyPointOut]
    disclaimer: str = DEMO_DISCLAIMER
