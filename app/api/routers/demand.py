"""`/api/v1/demand` - usage, forecast, control and savings for the national grid.

Anyone can read and simulate: everything comes from public data. Only a signed-in operator (an
admin account) can approve a plan, release strange data or stop all plans, and each decision is
logged. AEOLUS gives advice only; it is not connected to any switch, meter or power plant.
"""

from datetime import date
from typing import Any

from fastapi import APIRouter, Request, Response

from app.api.deps import AdminUser, DbSession
from app.core.errors import ConflictError
from app.core.rate_limit import limiter
from app.schemas.demand import DecisionIn, MeterIn, PlanIn
from app.services import (
    decision_service,
    demand_proof,
    demand_service,
    meter_service,
    sealed_service,
)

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


@router.get("/sealed", summary="Forecasts written before the day, marked by the grid log (no auth)")
@limiter.limit("120/minute")
def sealed(request: Request) -> dict[str, Any]:
    return sealed_service.record()


@router.get("/meter/test", summary="How the site forecast did on meters it never saw (no auth)")
def meter_test() -> dict[str, Any]:
    return meter_service.tested()


@router.get("/meter/example.csv", summary="Four months of a real factory's meter (no auth)")
def meter_example() -> Response:
    return Response(meter_service.example_csv(), media_type="text/csv")


@router.post(
    "/meter",
    summary="Plan one site from its own meter file; nothing is stored (no auth)",
    responses={422: {"description": "METER_FILE: the file cannot be used, and why"}},
)
@limiter.limit("30/minute")
def meter(request: Request, body: MeterIn) -> dict[str, Any]:
    if body.text is None:
        start, use = meter_service.example(body.example)
        filled = 0
        name = meter_service.EXAMPLES[body.example]
    else:
        start, use, filled = meter_service.read(body.text, body.unit)
        name = body.name
    return meter_service.study(
        start, use, share=body.share_pct / 100, tariff=body.tariff, any_hour=body.any_hour,
        day=body.day, name=name, filled=filled,
    )  # fmt: skip


@router.get("/drills", summary="Safety drills, run now: bad plans and false data (no auth)")
@limiter.limit("60/minute")
def drills(request: Request, day: date = demand_proof.DRILL_DAY) -> dict[str, Any]:
    return demand_proof.drills(day)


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
def plan(request: Request, body: PlanIn, db: DbSession) -> dict[str, Any]:
    return _make(body, db)


@router.post("/plan/csv", summary="The same plan as a table for a spreadsheet (no auth)")
@limiter.limit("60/minute")
def plan_csv(request: Request, body: PlanIn, db: DbSession) -> Response:
    return Response(demand_proof.as_csv(*_to_give_out(body, db)), media_type="text/csv")


@router.post(
    "/plan/event",
    summary="The same plan in the shape of an OpenADR 3 event, for a utility's system (no auth)",
)
@limiter.limit("60/minute")
def plan_event(request: Request, body: PlanIn, db: DbSession) -> dict[str, Any]:
    return demand_proof.as_event(*_to_give_out(body, db))


@router.post(
    "/plan/verify",
    summary="Was this plan made here, unchanged, approved, and is it still valid? (no auth)",
)
@limiter.limit("60/minute")
def verify(request: Request, plan: dict[str, Any], db: DbSession) -> dict[str, bool]:
    genuine = demand_service.is_genuine(plan)
    return {
        "genuine": genuine,
        "approved": genuine and decision_service.is_approved(db, demand_service.plan_id(plan)),
        "expired": demand_service.is_expired(plan),
    }


@router.get("/decisions", summary="The operators' decision log, without names (no auth)")
@limiter.limit("120/minute")
def decisions(request: Request, db: DbSession) -> dict[str, Any]:
    return decision_service.log(db)


@router.post(
    "/decisions",
    status_code=201,
    summary="Approve or reject a plan, release strange data, stop or start (admin)",
    responses={
        401: {"description": "Not signed in"},
        403: {"description": "Signed in, but not an operator (ADMIN_ONLY)"},
        409: {"description": "PLANS_STOPPED, DATA_NOT_CHECKED or NOTHING_TO_CHECK"},
    },
)
@limiter.limit("30/minute")
def decide(request: Request, body: DecisionIn, user: AdminUser, db: DbSession) -> dict[str, Any]:
    made = _make(body.plan, db) if body.plan else None
    decision_service.add(db, user.id, body.decision, made)
    return decision_service.log(db)


def _to_give_out(body: PlanIn, db: DbSession) -> tuple[dict[str, Any], bool]:
    if decision_service.is_stopped(db):
        raise ConflictError("The operator has stopped all plans.", code="PLANS_STOPPED")
    made = _make(body, db)
    if made["needsPerson"]:
        raise ConflictError(
            "Yesterday's data looks strange. A person must check it first.",
            code="DATA_NOT_CHECKED", details={"why": made["dataCheck"]["why"]},
        )  # fmt: skip
    return made, decision_service.is_approved(db, made["planId"])


def _make(body: PlanIn, db: DbSession) -> dict[str, Any]:
    limits = demand_service.Limits(body.max_added_mw, tuple(body.blocked_hours), body.careful)

    def once(data_checked: bool) -> dict[str, Any]:
        if body.day is None:
            return demand_service.today_plan(body.sizes(), body.wind_mw, limits, data_checked)
        return demand_service.replay(body.day, body.sizes(), body.wind_mw, limits, data_checked)

    made = once(False)
    if made["needsPerson"]:
        day = date.fromisoformat(made["day"])
        if decision_service.is_released(db, day, made["dataCheck"]["why"]):
            made = once(True)
    return made
