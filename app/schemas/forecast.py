"""Pydantic schemas for site wind forecast responses (snake_case)."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator

from app.schemas.resource import DEMO_DISCLAIMER


def _coerce_query_int(value: object) -> object:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lstrip("+-").isdigit():
            return int(stripped)
    return value


ForecastHours = Annotated[Literal[24, 48, 72], BeforeValidator(_coerce_query_int)]


class ForecastPointOut(BaseModel):
    timestamp: str
    wind_speed_ms: float
    wind_direction_deg: float | None
    estimated_power_kw: float
    interval_energy_kwh: float


class SiteForecastOut(BaseModel):
    site_id: uuid.UUID
    forecast_source: str
    generated_at: datetime
    forecast_hours: ForecastHours
    wind_height_m: int
    hub_height_m: int
    height_difference_m: float
    turbine_class_id: str
    n_turbines: int
    rated_capacity_kw: float
    assumptions: list[str]
    series: list[ForecastPointOut]
    total_estimated_energy_kwh: float
    estimated_capacity_factor: float | None
    stale: bool
    disclaimer: str = DEMO_DISCLAIMER
