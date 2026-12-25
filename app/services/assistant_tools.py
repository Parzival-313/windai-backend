"""More assistant tools: finance, forecast, and dashboard control.

- `get_financials` and `get_forecast` reuse the existing services (the same numbers as the
  Finance tab and `/sites/{id}/forecast`); results are compacted for the model.
- `dashboard_action` changes only what the user SEES (view, selected site, panel, basemap,
  camera, theme). The server checks the arguments and returns a `ui_action` for the app; the
  browser carries it out. It never changes data.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models.user import User
from app.schemas.advisor import FinancialAssumptionsOverride
from app.services import (
    demand_service,
    design_tools,
    financial_service,
    forecast_service,
    ml_service,
    site_service,
    yield_service,
)

UI_KEY = "ui_action"

VIEWS = ("2d", "3d", "wind_map")
PANELS = ("overview", "wind", "yield", "finance", "report", "assistant")
BASEMAPS = ("satellite", "streets", "topo", "dark")
DASHBOARD_ACTIONS = (
    "show_view",
    "select_site",
    "open_panel",
    "set_basemap",
    "fly_to",
    "show_region",
    "set_terrain",
    "set_orbit",
    "set_theme",
)

RULES = (
    "Dashboard control:\n"
    "- You can operate the dashboard for the user with `dashboard_action`: switch the view "
    "(2d map, 3d twin, wind_map = Global Wind Atlas map), select a site, open a panel "
    "(overview, wind, yield, finance, report), change the basemap, fly to a lat/lon, show the "
    "whole region, toggle map terrain, 3D orbit, or the theme. When the user asks to see, show, "
    "open, go to or switch something, do it with this tool, then confirm in one short sentence.\n"
    "- After you create a site, the app selects it on its own; do not call select_site for it.\n"
    "- The wind_map view shows Global Wind Atlas mean wind speed at 100 m for display only. "
    "Never quote numbers from it or use it in calculations; yields use the ERA5 study grid and "
    "reference points.\n"
    "- Finance: `get_financials` gives LCOE, NPV and IRR in BDT for physics (conservative) and "
    "AI (upper-range) yield, with illustrative assumptions; say they are illustrative.\n"
    "- Forecast: `get_forecast` gives the next 24/48/72 h of wind and energy (Open-Meteo)."
)

_SITE = {"type": "string", "description": "A site's id (UUID) or name; omit for the active site."}


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


TOOLS: list[dict[str, Any]] = [
    _fn(
        "get_financials",
        "LCOE, NPV and IRR (BDT, illustrative assumptions) for one site, for both the physics "
        "and the AI-corrected yield. Optional overrides change only this answer.",
        {
            "site": _SITE,
            "capex_bdt_per_mw": {"type": "number", "description": "Build cost, BDT per MW."},
            "tariff_bdt_per_mwh": {"type": "number", "description": "Tariff, BDT per MWh."},
            "discount_rate": {
                "type": "number",
                "description": "Discount rate as a fraction, e.g. 0.1 for 10%.",
            },
        },
        [],
    ),
    _fn(
        "get_forecast",
        "Wind and energy forecast for one site for the next 24, 48 or 72 hours (Open-Meteo).",
        {"site": _SITE, "hours": {"type": "integer", "enum": [24, 48, 72]}},
        [],
    ),
    _fn(
        "plan_demand",
        "Demand response for Bangladesh's national grid: forecast one day's hourly demand and "
        "move flexible use (irrigation pumps, rickshaw charging, cooling, factories) to better "
        "hours. Returns the peak cut, power cuts avoided, fuel cost and safety checks.",
        {
            "day": {
                "type": "string",
                "description": "A day of 2026 as YYYY-MM-DD to replay; omit for today's grid.",
            },
            "wind_mw": {"type": "number", "description": "New wind farms at sea in MW, 0 to 2000."},
        },
        [],
    ),
    _fn(
        "dashboard_action",
        "Operate the dashboard the user is looking at (changes the view only, never data).",
        {
            "action": {"type": "string", "enum": list(DASHBOARD_ACTIONS)},
            "view": {"type": "string", "enum": list(VIEWS), "description": "For show_view."},
            "site": {**_SITE, "description": "For select_site: a site id or name."},
            "panel": {"type": "string", "enum": list(PANELS), "description": "For open_panel."},
            "basemap": {
                "type": "string",
                "enum": list(BASEMAPS),
                "description": "For set_basemap.",
            },
            "lat": {"type": "number", "description": "For fly_to."},
            "lon": {"type": "number", "description": "For fly_to."},
            "zoom": {"type": "number", "minimum": 3, "maximum": 17, "description": "For fly_to."},
            "on": {"type": "boolean", "description": "For set_terrain and set_orbit."},
            "theme": {"type": "string", "enum": ["dark", "light"], "description": "For set_theme."},
        },
        ["action"],
    ),
]
NAMES = frozenset(t["function"]["name"] for t in TOOLS)


class _Bad(Exception):
    def __init__(self, message: str, code: str = "INVALID_ARGUMENTS") -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _site(db: Session, owner: User, args: dict, default: uuid.UUID | None) -> uuid.UUID:
    try:
        return design_tools._site_id(db, owner, args.get("site"), default)
    except design_tools._ArgError as exc:
        raise _Bad(exc.message, exc.code) from exc


def _choice(args: dict, key: str, allowed: tuple[str, ...]) -> str:
    value = str(args.get(key) or "").strip().lower()
    if value not in allowed:
        raise _Bad(f"{key} must be one of: {', '.join(allowed)}.")
    return value


def _number(args: dict, key: str, low: float, high: float) -> float:
    value = args.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise _Bad(f"{key} must be a number from {low} to {high}.")
    return float(value)


def _financials(db: Session, owner: User, args: dict, default: uuid.UUID | None) -> dict:
    sid = _site(db, owner, args, default)
    given = {
        k: args[k]
        for k in ("capex_bdt_per_mw", "tariff_bdt_per_mwh", "discount_rate")
        if args.get(k) not in (None, "")
    }
    try:
        overrides = FinancialAssumptionsOverride(**given) if given else None
    except ValueError as exc:
        raise _Bad(f"Invalid finance assumption: {exc}") from exc
    physics = yield_service.get_site_yield(db, owner, sid)
    ml = ml_service.get_site_yield_ml(db, owner, sid)
    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=physics.physics_aep_mwh,
        ml_aep_mwh=ml.corrected_aep_mwh,
        n_turbines=physics.n_turbines,
        rated_power_kw=physics.rated_power_kw,
        overrides=overrides,
    ).model_dump(mode="json")
    out["site_id"] = str(sid)
    return out


def _forecast(db: Session, owner: User, args: dict, default: uuid.UUID | None) -> dict:
    sid = _site(db, owner, args, default)
    hours = args.get("hours") or 24
    if hours not in (24, 48, 72):
        raise _Bad("hours must be 24, 48 or 72.")
    f = forecast_service.get_site_forecast(db, owner, sid, hours=hours)
    speeds = [p.wind_speed_ms for p in f.series]
    peak = max(f.series, key=lambda p: p.wind_speed_ms) if f.series else None
    return {
        "site_id": str(sid),
        "source": f.forecast_source,
        "hours": f.forecast_hours,
        "wind_height_m": f.wind_height_m,
        "turbine_class_id": f.turbine_class_id,
        "n_turbines": f.n_turbines,
        "mean_wind_speed_ms": round(sum(speeds) / len(speeds), 2) if speeds else None,
        "max_wind_speed_ms": round(peak.wind_speed_ms, 2) if peak else None,
        "max_wind_at": peak.timestamp if peak else None,
        "total_estimated_energy_mwh": round(f.total_estimated_energy_kwh / 1000, 1),
        "estimated_capacity_factor": f.estimated_capacity_factor,
        "stale": f.stale,
        "assumptions": f.assumptions,
        "disclaimer": f.disclaimer,
    }


def _demand(args: dict) -> dict:
    day = args.get("day")
    try:
        when = date.fromisoformat(day) if day else None
    except (TypeError, ValueError):
        raise _Bad("INVALID_DAY", "day must look like 2026-08-30.") from None
    wind = _number(args, "wind_mw", 0, 2000) if args.get("wind_mw") is not None else 0.0
    if when is None:
        plan = demand_service.today_plan({}, wind)
    else:
        plan = demand_service.replay(when, {}, wind)
    peak = max(range(24), key=lambda h: plan["forecast"][h])
    return {
        **{k: plan[k] for k in ("day", "isReplay", "savings", "checks", "planId")},
        "forecast_error_pct": plan.get("forecastErrorPct"),
        "forecast_peak": {"hour": peak, "mw": plan["forecast"][peak]},
        "hourly_forecast_mw": plan["forecast"],
        "hourly_change_mw": plan["change"],
        "note": "Advice only; no equipment is controlled. For today, savings assume the plants run "
        "as they did yesterday. valueBdt prices each avoided kWh of power cut as oil power.",
    }


def _dashboard(db: Session, owner: User, args: dict, default: uuid.UUID | None) -> dict:
    action = _choice(args, "action", DASHBOARD_ACTIONS)
    ui: dict[str, Any] = {"action": action}
    if action == "show_view":
        ui["view"] = _choice(args, "view", VIEWS)
    elif action == "select_site":
        if not str(args.get("site") or "").strip():
            raise _Bad("select_site needs a site id or name.")
        sid = _site(db, owner, args, None)
        site = site_service.get_site(db, owner, sid)
        ui.update(site_id=str(site.id), site_name=site.name)
    elif action == "open_panel":
        ui["panel"] = _choice(args, "panel", PANELS)
    elif action == "set_basemap":
        ui["basemap"] = _choice(args, "basemap", BASEMAPS)
    elif action == "fly_to":
        ui["lat"] = _number(args, "lat", -90, 90)
        ui["lon"] = _number(args, "lon", -180, 180)
        if args.get("zoom") is not None:
            ui["zoom"] = _number(args, "zoom", 3, 17)
    elif action in ("set_terrain", "set_orbit"):
        if not isinstance(args.get("on"), bool):
            raise _Bad(f"{action} needs on: true or false.")
        ui["on"] = args["on"]
    elif action == "set_theme":
        ui["theme"] = _choice(args, "theme", ("dark", "light"))
    return {"status": "done_in_app", "applied": ui, UI_KEY: ui}


def execute(
    db: Session,
    owner: User,
    name: str,
    args: dict[str, Any],
    *,
    default_site_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    try:
        if name == "get_financials":
            return _financials(db, owner, args, default_site_id)
        if name == "get_forecast":
            return _forecast(db, owner, args, default_site_id)
        if name == "plan_demand":
            return _demand(args)
        if name == "dashboard_action":
            return _dashboard(db, owner, args, default_site_id)
        return {"error": "UNKNOWN_TOOL", "message": f"Unknown tool '{name}'."}
    except _Bad as exc:
        return {"error": exc.code, "message": exc.message}
    except AppError as exc:
        return {"error": exc.code, "message": exc.message}


def app_events(result: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, dict]]]:
    """Split a tool result into (what the model sees, frames for the app)."""
    events = []
    view = dict(result)
    for key in (design_tools.ACTION_KEY, UI_KEY):
        if key in view:
            events.append((key, view.pop(key)))
    return view, events
