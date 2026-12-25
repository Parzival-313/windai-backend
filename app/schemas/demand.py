from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.schemas.base import CamelModel


class PlanIn(CamelModel):
    day: date | None = Field(default=None, description="A day of 2026 to replay; empty = today.")
    irrigation: float | None = Field(default=None, ge=0, le=2000, description="MW")
    rickshaws: float | None = Field(default=None, ge=0, le=1000, description="MW")
    cooling: float | None = Field(default=None, ge=0, le=600, description="MW")
    industry: float | None = Field(default=None, ge=0, le=600, description="MW")
    wind_mw: float = Field(
        default=0,
        ge=0,
        le=2000,
        description="New wind farms at sea, at the ten best Sea Atlas places",
    )
    # The control room's own limits. They always win over the plan.
    max_added_mw: float = Field(default=900, ge=0, le=900, description="Most load added in an hour")
    blocked_hours: list[Annotated[int, Field(ge=0, le=23)]] = Field(
        default_factory=list, max_length=24, description="Hours in which no load may be added"
    )
    careful: bool = Field(
        default=False, description="Add nothing in hours that had power cuts the day before"
    )

    def sizes(self) -> dict[str, float]:
        keys = ("irrigation", "rickshaws", "cooling", "industry")
        return {k: v for k in keys if (v := getattr(self, k)) is not None}


class DecisionIn(CamelModel):
    """What a signed-in operator decides. The server makes the plan again; it trusts no copy."""

    decision: Literal["approved", "rejected", "data_checked", "stopped", "started"]
    plan: PlanIn | None = None

    @model_validator(mode="after")
    def _needs_plan(self) -> "DecisionIn":
        if (self.plan is None) != (self.decision in ("stopped", "started")):
            raise ValueError("A plan is needed to approve, reject or release, and only then")
        return self
