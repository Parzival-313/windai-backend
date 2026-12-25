"""Simulated turbine anomaly lab (median/MAD detector). All data is simulated and labelled so."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body

from app.api.deps import CurrentUser, DbSession
from app.schemas.anomaly import AnomalyLabIn, AnomalyLabOut
from app.services import anomaly_service

router = APIRouter(prefix="/sites", tags=["anomaly-lab"])


@router.post(
    "/{site_id}/anomaly-lab",
    response_model=AnomalyLabOut,
    summary="Run the SIMULATED anomaly lab (median/MAD detector) for one of your sites",
    responses={
        401: {"description": "Not authenticated / invalid token"},
        404: {"description": "Unknown site id, or not yours (SITE_NOT_FOUND)"},
        422: {"description": "Validation error (VALIDATION_ERROR, details.fields)"},
    },
)
def run_anomaly_lab(
    site_id: uuid.UUID, user: CurrentUser, db: DbSession, body: Annotated[AnomalyLabIn, Body()]
) -> AnomalyLabOut:
    return anomaly_service.run_site_lab(db, user, site_id, body)
