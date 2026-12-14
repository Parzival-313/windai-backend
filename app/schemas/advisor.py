"""Pydantic schemas for the LangGraph advisor endpoint (`POST /api/v1/advisor`)."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.ml import RangeCfOut
from app.schemas.resource import DEMO_DISCLAIMER, MatchedReferenceOut

MAX_QUESTION_LENGTH = 1000
MAX_ADVISOR_SITES = 5

AdvisorLanguage = Literal["en", "bn"]
AdvisorActionKind = Literal["llm", "service", "node"]
AdvisorActionStatus = Literal["completed", "failed", "skipped"]


class AdvisorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=1,
        max_length=MAX_QUESTION_LENGTH,
        description="User question for the wind-farm advisor (1–1000 characters).",
    )
    site_ids: list[uuid.UUID] | None = Field(
        default=None,
        max_length=MAX_ADVISOR_SITES,
        description="Optional list of up to 5 owned site UUIDs to evaluate directly.",
    )
    language: AdvisorLanguage | None = Field(
        default=None,
        description="Optional response language override ('en' or 'bn').",
    )

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank.")
        return stripped

    @field_validator("site_ids", mode="after")
    @classmethod
    def _validate_site_ids(cls, value: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        if value is None:
            return None
        if not value:
            return None
        return list(dict.fromkeys(value))


class AdvisorResourceOut(BaseModel):
    mean_ws_ms: float
    weibull_k: float
    weibull_a: float
    dominant_dir_deg: float
    air_density: float
    matched_reference: MatchedReferenceOut


class AdvisorPhysicsOut(BaseModel):
    aep_mwh: float
    capacity_factor: float
    turbine_class_id: str
    n_turbines: int
    rated_power_kw: float


class AdvisorMLOut(BaseModel):
    aep_mwh: float
    capacity_factor: float
    correction_factor: float
    range_cf: RangeCfOut
    caveat: str


class AdvisorTechnicalOut(BaseModel):
    resource: AdvisorResourceOut
    physics: AdvisorPhysicsOut
    ml: AdvisorMLOut


class AdvisorSiteOut(BaseModel):
    site_id: uuid.UUID
    name: str
    extrapolating: bool
    technical: AdvisorTechnicalOut


class AdvisorRankingRowOut(BaseModel):
    rank: int
    total: int
    site_id: uuid.UUID
    name: str
    sort_metric: Literal["physics_cf"] = "physics_cf"
    physics_aep_mwh: float
    physics_cf: float
    ml_aep_mwh: float
    ml_cf: float
    ml_correction_factor: float
    extrapolating: bool
    note: str | None = None


class AdvisorActionOut(BaseModel):
    name: str
    kind: AdvisorActionKind
    status: AdvisorActionStatus
    summary: str
    duration_ms: float


class AdvisorOut(BaseModel):
    answer: str
    language: AdvisorLanguage
    sites: list[AdvisorSiteOut]
    ranking: list[AdvisorRankingRowOut]
    actions: list[AdvisorActionOut]
    sources: list[str]
    disclaimer: str = DEMO_DISCLAIMER
