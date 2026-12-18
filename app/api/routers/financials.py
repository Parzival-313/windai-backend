"""Screening economics of one site (LCOE, NPV, IRR in BDT) without the LLM advisor."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser, DbSession
from app.schemas.advisor import AdvisorFinancialOut, FinancialAssumptionsOverride
from app.services import financial_service, ml_service, yield_service

router = APIRouter(prefix="/sites", tags=["financials"])


@router.get(
    "/{site_id}/financials",
    response_model=AdvisorFinancialOut,
    summary="LCOE, NPV and IRR (BDT, illustrative assumptions) for physics and ML-corrected AEP",
    responses={
        401: {"description": "Not authenticated / invalid token"},
        404: {"description": "Unknown site id, or not yours (SITE_NOT_FOUND)"},
        422: {"description": "Validation error (VALIDATION_ERROR)"},
    },
)
def site_financials(
    site_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    capex_bdt_per_mw: Annotated[float | None, Query(gt=0, le=2_000_000_000)] = None,
    tariff_bdt_per_mwh: Annotated[float | None, Query(ge=0, le=500_000)] = None,
    discount_rate: Annotated[float | None, Query(ge=0, le=1)] = None,
) -> AdvisorFinancialOut:
    physics = yield_service.get_site_yield(db, user, site_id)
    ml = ml_service.get_site_yield_ml(db, user, site_id)
    given = {
        k: v
        for k, v in {
            "capex_bdt_per_mw": capex_bdt_per_mw,
            "tariff_bdt_per_mwh": tariff_bdt_per_mwh,
            "discount_rate": discount_rate,
        }.items()
        if v is not None
    }
    return financial_service.evaluate_site_financials(
        physics_aep_mwh=physics.physics_aep_mwh,
        ml_aep_mwh=ml.corrected_aep_mwh,
        n_turbines=physics.n_turbines,
        rated_power_kw=physics.rated_power_kw,
        overrides=FinancialAssumptionsOverride(**given) if given else None,
    )
