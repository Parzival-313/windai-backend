from datetime import date

from pydantic import Field

from app.schemas.base import CamelModel


class PlanIn(CamelModel):
    day: date | None = Field(default=None, description="A day of 2026 to replay; empty = today.")
    irrigation: float | None = Field(default=None, ge=0, le=2000, description="MW")
    rickshaws: float | None = Field(default=None, ge=0, le=1000, description="MW")
    cooling: float | None = Field(default=None, ge=0, le=600, description="MW")
    industry: float | None = Field(default=None, ge=0, le=600, description="MW")
    wind_mw: float = Field(default=0, ge=0, le=2000, description="Extra wind farms, MW")

    def sizes(self) -> dict[str, float]:
        keys = ("irrigation", "rickshaws", "cooling", "industry")
        return {k: v for k in keys if (v := getattr(self, k)) is not None}
