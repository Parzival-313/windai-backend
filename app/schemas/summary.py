"""Pydantic schemas for site AI executive summary (`POST /api/v1/sites/{id}/summary`)."""

import uuid
from typing import Literal

from pydantic import BaseModel

from app.schemas.aep import SiteYieldOut
from app.schemas.ml import SiteYieldMLOut
from app.schemas.resource import DEMO_DISCLAIMER, SiteResourceOut

SummaryLanguage = Literal["en", "bn"]


class SiteSummaryIn(BaseModel):
    language: SummaryLanguage = "en"


class SiteSummaryOut(BaseModel):
    site_id: uuid.UUID
    site_name: str
    language: SummaryLanguage
    summary: str
    model_used: str
    warnings: list[str]
    resource: SiteResourceOut
    physics_yield: SiteYieldOut
    ml_yield: SiteYieldMLOut
    disclaimer: str = DEMO_DISCLAIMER
