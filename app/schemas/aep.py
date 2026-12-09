"""Pydantic schemas for site physics energy yield responses (snake_case)."""

import uuid

from pydantic import BaseModel

from app.schemas.resource import DEMO_DISCLAIMER, MatchedReferenceOut


class SiteYieldOut(BaseModel):
    site_id: uuid.UUID
    matched_reference: MatchedReferenceOut
    turbine_class_id: str
    n_turbines: int
    rated_power_kw: float
    physics_aep_mwh: float
    physics_cf: float
    disclaimer: str = DEMO_DISCLAIMER
