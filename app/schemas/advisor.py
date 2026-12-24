"""Pydantic schemas for the LangGraph advisor endpoint (`POST /api/v1/advisor`)."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.ml import RangeCfOut
from app.schemas.resource import DEMO_DISCLAIMER, MatchedReferenceOut
from app.schemas.summary import SummaryLanguage

MAX_QUESTION_LENGTH = 1000
MAX_ADVISOR_SITES = 5
ASSUMPTION_LABEL = "illustrative assumption, not Bangladesh market data"
ML_FINANCIAL_CAVEAT = (
    "AI-based financial figures are an upper-range screening scenario built on "
    "placeholder assumptions, not a prediction or bankable forecast."
)

AdvisorLanguage = SummaryLanguage
AdvisorActionKind = Literal["llm", "service", "node"]
AdvisorActionStatus = Literal["completed", "failed", "skipped"]
ReportSectionKey = Literal[
    "site_overview",
    "wind_resource",
    "yield_comparison",
    "financial",
    "forecast",
    "data_sources",
    "limitations",
    "disclaimer",
]


class FinancialAssumptionsOverride(BaseModel):
    """Optional per-request financial overrides (illustrative BDT screening inputs)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    capex_bdt_per_mw: float | None = Field(default=None, gt=0.0, le=2_000_000_000.0)
    fixed_opex_bdt_per_mw_year: float | None = Field(default=None, ge=0.0, le=500_000_000.0)
    variable_opex_bdt_per_mwh: float | None = Field(default=None, ge=0.0, le=500_000.0)
    tariff_bdt_per_mwh: float | None = Field(default=None, ge=0.0, le=500_000.0)
    discount_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    project_life_years: int | None = Field(default=None, ge=1, le=40)
    degradation_per_year: float | None = Field(default=None, ge=0.0, le=0.05)


class FinancialAssumptions(BaseModel):
    """Resolved financial screening assumptions used for LCOE and NPV calculations."""

    model_config = ConfigDict(allow_inf_nan=False)

    capex_bdt_per_mw: float = Field(gt=0.0, le=2_000_000_000.0)
    fixed_opex_bdt_per_mw_year: float = Field(ge=0.0, le=500_000_000.0)
    variable_opex_bdt_per_mwh: float = Field(ge=0.0, le=500_000.0)
    tariff_bdt_per_mwh: float = Field(ge=0.0, le=500_000.0)
    discount_rate: float = Field(ge=0.0, le=1.0)
    project_life_years: int = Field(ge=1, le=40)
    degradation_per_year: float = Field(ge=0.0, le=0.05)


class FinancialScenarioOut(BaseModel):
    lcoe_bdt_per_mwh: float | None
    npv_bdt: float
    lcoe_note: str | None = None
    # Internal rate of return of the project cash flows (a fraction, 0.12 = 12 %). `None` when
    # the cash flows have no IRR in the search range; `irr_note` then says why. Never guessed.
    irr: float | None = None
    irr_note: str | None = None
    scenario_label: str


class AdvisorFinancialOut(BaseModel):
    currency: Literal["BDT"] = "BDT"
    capacity_mw: float
    physics: FinancialScenarioOut
    ml: FinancialScenarioOut
    assumptions: FinancialAssumptions
    assumption_label: str = ASSUMPTION_LABEL
    ml_caveat: str = ML_FINANCIAL_CAVEAT
    disclaimer: str = DEMO_DISCLAIMER


class AdvisorInsightOut(BaseModel):
    """Optional LLM commentary (deep analysis) over facts computed in code.

    `facts` is exactly what the model was shown, so every number in `text` can be checked.
    `status == "failed"` carries an `error_code`; there is no substitute text.
    """

    kind: Literal["financial", "comparison"]
    status: Literal["ok", "failed"]
    text: str | None = None
    model_used: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    facts: list[dict[str, Any]]
    data_note: str = (
        "Facts come from the platform's own calculations and reference sites; there is no live "
        "market data. Costs are illustrative assumptions."
    )
    disclaimer: str = DEMO_DISCLAIMER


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
    assumptions: FinancialAssumptionsOverride | None = Field(
        default=None,
        description=(
            "Optional validated financial assumption overrides (illustrative BDT screening inputs)."
        ),
    )
    deep_analysis: bool = Field(
        default=False,
        description=(
            "When true, the financial and compare steps each add one LLM commentary over "
            "sensitivity and benchmark facts computed in code (2 extra LLM calls)."
        ),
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
    financial: AdvisorFinancialOut | None = None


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


class AdvisorReportSectionOut(BaseModel):
    key: ReportSectionKey
    title: str
    data: dict[str, Any]


class AdvisorReportOut(BaseModel):
    language: AdvisorLanguage
    sections: list[AdvisorReportSectionOut]
    disclaimer: str = DEMO_DISCLAIMER


class AdvisorOut(BaseModel):
    answer: str
    language: AdvisorLanguage
    sites: list[AdvisorSiteOut]
    ranking: list[AdvisorRankingRowOut]
    report: AdvisorReportOut
    actions: list[AdvisorActionOut]
    sources: list[str]
    financial_insight: AdvisorInsightOut | None = None
    comparison_insight: AdvisorInsightOut | None = None
    disclaimer: str = DEMO_DISCLAIMER
