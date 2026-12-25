"""`/api/v1/demand` - usage, forecast, control and savings for the national grid.

Public and read-only: everything comes from public data and nothing is stored. AEOLUS gives
advice only; it is not connected to any switch, meter or power plant.
"""

from typing import Any

from fastapi import APIRouter, Request, Response

from app.core.errors import AppError
from app.core.rate_limit import limiter
from app.schemas.demand import PlanIn
from app.services import demand_proof, demand_service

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


@router.get(
    "/wind-backtest",
    summary="The same year with new wind farms at sea: ranges, cost, payback (no auth)",
)
def wind_backtest() -> dict[str, Any]:
    return demand_proof.saved()


@router.get("/drills", summary="Safety drills, run now: bad plans and false data (no auth)")
@limiter.limit("60/minute")
def drills(request: Request) -> dict[str, Any]:
    return demand_proof.drills()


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
    return _make(body)


@router.post("/plan/csv", summary="The same plan as a table for a spreadsheet (no auth)")
@limiter.limit("60/minute")
def plan_csv(request: Request, body: PlanIn) -> Response:
    return Response(demand_proof.as_csv(_to_give_out(body)), media_type="text/csv")


@router.post(
    "/plan/event",
    summary="The same plan in the shape of an OpenADR 3 event, for a utility's system (no auth)",
)
@limiter.limit("60/minute")
def plan_event(request: Request, body: PlanIn) -> dict[str, Any]:
    return demand_proof.as_event(_to_give_out(body))


@router.post("/plan/verify", summary="Was this plan made here, and is it unchanged? (no auth)")
@limiter.limit("60/minute")
def verify(request: Request, plan: dict[str, Any]) -> dict[str, bool]:
    return {"genuine": demand_service.is_genuine(plan)}


def _to_give_out(body: PlanIn) -> dict[str, Any]:
    made = _make(body)
    if made["needsPerson"]:
        raise AppError(
            "Yesterday's data looks strange. A person must check it first.",
            code="DATA_NOT_CHECKED", status_code=409,
            details={"why": made["dataCheck"]["why"]},
        )  # fmt: skip
    return made


def _make(body: PlanIn) -> dict[str, Any]:
    limits = demand_service.Limits(body.max_added_mw, tuple(body.blocked_hours))
    if body.day is None:
        return demand_service.today_plan(body.sizes(), body.wind_mw, limits, body.data_checked)
    return demand_service.replay(body.day, body.sizes(), body.wind_mw, limits, body.data_checked)
