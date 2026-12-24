"""`/api/v1/demand` - usage, forecast, control and savings for the national grid.

Public and read-only: everything comes from public data and nothing is stored. AEOLUS gives
advice only; it is not connected to any switch, meter or power plant.
"""

from typing import Any

from fastapi import APIRouter, Request

from app.core.rate_limit import limiter
from app.schemas.demand import PlanIn
from app.services import demand_service

router = APIRouter(prefix="/demand", tags=["demand response"])


@router.get("/days", summary="Days that can be replayed, and a few good examples (no auth)")
def days() -> dict[str, Any]:
    return demand_service.days()


@router.get("/assumptions", summary="Every input and its source (no auth)")
def assumptions() -> dict[str, Any]:
    return demand_service.assumptions()


@router.get(
    "/backtest",
    summary="The proof: every complete day of 2026, planned blind, scored on real data (no auth)",
)
def backtest() -> dict[str, Any]:
    return demand_service.default_backtest()


@router.post(
    "/plan",
    summary="Plan one day: forecast, load shifting, safety checks, savings (no auth)",
    responses={
        404: {"description": "No complete grid data for that day (DAY_NOT_FOUND)"},
        422: {"description": "Invalid input, or no plan passes the grid checks (PLAN_NOT_SAFE)"},
        429: {"description": "Too many requests"},
        503: {"description": "The operator's live log cannot be read (LIVE_LOG_UNAVAILABLE)"},
    },
)
@limiter.limit("240/minute")  # one Wi-Fi is one address, and each slider move asks again
def plan(request: Request, body: PlanIn) -> dict[str, Any]:
    if body.day is None:
        return demand_service.today_plan(body.sizes(), body.wind_mw)
    return demand_service.replay(body.day, body.sizes(), body.wind_mw)
