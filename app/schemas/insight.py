"""AI insights and site scores shown across the dashboard."""

import uuid
from typing import Literal

from pydantic import ConfigDict, Field

from app.schemas.advisor import FinancialAssumptionsOverride
from app.schemas.base import CamelModel

InsightTopic = Literal["overview", "wind", "yield", "finance", "layout"]


class ScorePartOut(CamelModel):
    key: Literal["wind", "economics", "seabed", "access", "storms", "layout"]
    label: str
    score: int | None = Field(description="0-100; null when there is no data for this place.")
    weight: int
    detail: str


class SiteScoreOut(CamelModel):
    site_id: uuid.UUID
    site_name: str
    score: int = Field(description="0-100, the weighted mean of the parts that have data.")
    verdict: Literal["strong", "promising", "weak", "poor"]
    parts: list[ScorePartOut]
    cautions: list[str] = Field(default_factory=list)
    disclaimer: str


class InsightIn(CamelModel):
    model_config = ConfigDict(extra="forbid")

    topic: InsightTopic = "overview"
    assumptions: FinancialAssumptionsOverride | None = Field(
        None, description="Cost inputs on screen (snake_case), for the finance topic."
    )


class InsightOut(CamelModel):
    topic: InsightTopic
    source: Literal["ai", "calculated"] = Field(
        description="ai = written by the model and number-checked; calculated = the fallback text."
    )
    headline: str
    points: list[str]
    action: str
    model_used: str | None = None
    disclaimer: str


class HeatmapOut(CamelModel):
    """One entry per ~5 km sea cell, as parallel lists to keep the answer small."""

    step_deg: float
    lat: list[float] = Field(description="Cell centres.")
    lon: list[float]
    opportunity: list[int | None] = Field(
        description="0-100: share of suitable cells with less energy; null = ruled out."
    )
    capacity_factor_pct: list[float]
    depth_m: list[int]
    coast_km: list[int]
    cells_suitable: int
    how: str
    disclaimer: str
