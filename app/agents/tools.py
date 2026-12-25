"""The one set of tools every agent framework uses.

Each tool calls the same service function as its REST / MCP twin, for the CALLING user only
(ownership is checked here, never left to the model). A failure is an `AgentToolError` with a
typed code; `ToolBox.call` turns it into `{"status": "error", "error_code", "message"}` so the
model can report it, and records it in the run record. Nothing is retried or substituted.
"""

import uuid
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from app.agents.common import RunRecord
from app.core.errors import AppError
from app.db.session import get_sessionmaker
from app.mcp_server import _resolve_site_id
from app.models.user import User
from app.schemas.advisor import ASSUMPTION_LABEL
from app.schemas.anomaly import SIMULATION_NOTICE, AnomalyLabIn
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import (
    anomaly_service,
    design_tools,
    financial_service,
    forecast_service,
    ml_service,
    rag_service,
    resource_service,
    site_service,
    yield_service,
)

MAX_FLAGGED_RETURNED = 40


class AgentToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _site_id(db: Any, user: User, site_id: str, site_name: str) -> uuid.UUID:
    try:
        return _resolve_site_id(db, user, site_id or "", site_name or "")
    except ToolError as exc:
        text = str(exc)
        code = text.split(":", 1)[0] if text[:1].isupper() and ":" in text else "INVALID_INPUT"
        raise AgentToolError(code, text) from exc


def list_sites(db: Any, user: User) -> dict[str, Any]:
    sites = [site_service.site_out(s) for s in site_service.list_sites(db, user)]
    return {
        "count": len(sites),
        "sites": [{"site_id": str(s.id), "name": s.name, "turbine_class": s.model} for s in sites],
        "disclaimer": DEMO_DISCLAIMER,
    }


def site_resource(db: Any, user: User, site_id: str = "", site_name: str = "") -> dict[str, Any]:
    sid = _site_id(db, user, site_id, site_name)
    return resource_service.get_site_resource(db, user, sid).model_dump(mode="json")


def estimate_yield(db: Any, user: User, site_id: str = "", site_name: str = "") -> dict[str, Any]:
    sid = _site_id(db, user, site_id, site_name)
    physics = yield_service.get_site_yield(db, user, sid)
    ml = ml_service.get_site_yield_ml(db, user, sid)
    return {
        "site_id": str(sid),
        "physics": physics.model_dump(mode="json", exclude={"matched_reference", "disclaimer"}),
        "ml": ml.model_dump(mode="json", exclude={"matched_reference", "disclaimer"}),
        "extrapolating": ml.extrapolating,
        "disclaimer": DEMO_DISCLAIMER,
    }


def site_finance(db: Any, user: User, site_id: str = "", site_name: str = "") -> dict[str, Any]:
    sid = _site_id(db, user, site_id, site_name)
    physics = yield_service.get_site_yield(db, user, sid)
    ml = ml_service.get_site_yield_ml(db, user, sid)
    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=physics.physics_aep_mwh,
        ml_aep_mwh=ml.corrected_aep_mwh,
        n_turbines=physics.n_turbines,
        rated_power_kw=physics.rated_power_kw,
    )
    return {
        "site_id": str(sid),
        "physics_aep_mwh": physics.physics_aep_mwh,
        "ml_aep_mwh": ml.corrected_aep_mwh,
        "extrapolating": ml.extrapolating,
        **out.model_dump(mode="json"),
        "assumption_label": ASSUMPTION_LABEL,
    }


def forecast(
    db: Any, user: User, site_id: str = "", site_name: str = "", hours: int = 24
) -> dict[str, Any]:
    sid = _site_id(db, user, site_id, site_name)
    if hours not in (24, 48, 72):
        raise AgentToolError("INVALID_INPUT", "hours must be 24, 48 or 72.")
    out = forecast_service.get_site_forecast(db, user, sid, hours=hours)  # type: ignore[arg-type]
    return {
        "site_id": str(sid),
        "forecast_source": out.forecast_source,
        "forecast_hours": out.forecast_hours,
        "total_estimated_energy_kwh": out.total_estimated_energy_kwh,
        "estimated_capacity_factor": out.estimated_capacity_factor,
        "n_turbines": out.n_turbines,
        "stale": out.stale,
        "assumptions": out.assumptions,
        "disclaimer": DEMO_DISCLAIMER,
    }


def lake_climatology(db: Any, user: User, code: str) -> dict[str, Any]:
    from app.lake import service as lake_service

    return lake_service.site_climatology(code)


def lake_rank(
    db: Any, user: User, metric: str = "mean_ws_ms", state: str = "", limit: int = 5
) -> dict[str, Any]:
    from app.lake import service as lake_service

    return lake_service.rank_sites(metric=metric, limit=limit, state=state or None)


def layout_conflicts(db: Any, user: User, site_id: str = "", site_name: str = "") -> dict[str, Any]:
    from app.graph import service as graph_service

    sid = _site_id(db, user, site_id, site_name)
    return graph_service.layout_conflicts(user.id, sid)


def search_docs(db: Any, user: User, query: str) -> dict[str, Any]:
    hits = rag_service.search_docs(db, query, limit=4)
    return {"hits": [h.model_dump(mode="json") for h in hits], "disclaimer": DEMO_DISCLAIMER}


def simulate_anomalies(
    db: Any, user: User, site_id: str = "", site_name: str = "", scenario: str = "spike"
) -> dict[str, Any]:
    """SIMULATED series + median/MAD detector; the series itself is not returned (too long)."""
    sid = _site_id(db, user, site_id, site_name)
    try:
        params = AnomalyLabIn(scenario=scenario)  # type: ignore[arg-type]
    except ValidationError as exc:
        raise AgentToolError("INVALID_INPUT", exc.errors()[0]["msg"]) from exc
    out = anomaly_service.run_site_lab(db, user, sid, params)
    return {
        "simulated": True,
        "notice": SIMULATION_NOTICE,
        "site_id": str(sid),
        "scenario": out.scenario,
        "hours": out.hours,
        "seed": out.seed,
        "detector": out.detector.model_dump(mode="json"),
        "summary": out.summary.model_dump(mode="json"),
        "flagged_count": len(out.flagged_hours),
        "flagged_hours": out.flagged_hours[:MAX_FLAGGED_RETURNED],
        "injected_hours": out.injected_hours[:MAX_FLAGGED_RETURNED],
        "disclaimer": DEMO_DISCLAIMER,
    }


# --- site design: same rules as the chat assistant (app/services/design_tools.py) --------
# New sites only; an existing site is never edited or deleted; delete = a proposal the user
# applies. The result's `site_action` is moved into the run record by ToolBox.call.


def _design(db: Any, user: User, name: str, args: dict[str, Any]) -> dict[str, Any]:
    result = design_tools.execute(db, user, name, args)
    if "error" in result:
        raise AgentToolError(result["error"], result["message"])
    return result


def _site_ref(db: Any, user: User, site_id: str, site_name: str) -> str:
    return str(_site_id(db, user, site_id, site_name))


def suggest_locations(
    db: Any,
    user: User,
    region: str = "",
    metric: str = "",
    turbine_class_id: str = "",
    target_mw: float = 0,
    budget_bdt: float = 0,
    near: str = "",
    priority: str = "",
    max_depth_m: float = 0,
) -> dict[str, Any]:
    args = {
        "region": region,
        "near": near,
        "priority": priority,
        "max_depth_m": max_depth_m,
        "metric": metric,
        "turbine_class_id": turbine_class_id,
        "target_mw": target_mw,
        "budget_bdt": budget_bdt,
    }
    return _design(db, user, "suggest_site_locations", {k: v for k, v in args.items() if v})


def check_location(
    db: Any, user: User, near: str = "", lat: float = 0, lon: float = 0
) -> dict[str, Any]:
    args = {"near": near} if near else {"lat": lat, "lon": lon}
    return _design(db, user, "check_location", args)


def suggest_site_changes(
    db: Any, user: User, site_id: str = "", site_name: str = ""
) -> dict[str, Any]:
    site = _site_ref(db, user, site_id, site_name)
    return _design(db, user, "suggest_site_changes", {"site": site})


def create_best_site(
    db: Any,
    user: User,
    region: str = "",
    turbine_class_id: str = "",
    count: int = 0,
    target_mw: float = 0,
    budget_bdt: float = 0,
    near: str = "",
    priority: str = "",
    max_depth_m: float = 0,
) -> dict[str, Any]:
    args = {
        "region": region,
        "near": near,
        "priority": priority,
        "max_depth_m": max_depth_m,
        "turbine_class_id": turbine_class_id,
        "count": count,
        "target_mw": target_mw,
        "budget_bdt": budget_bdt,
    }
    return _design(db, user, "create_best_site", {k: v for k, v in args.items() if v})


def create_site_variant(
    db: Any,
    user: User,
    site_id: str = "",
    site_name: str = "",
    turbine_class_id: str = "",
    count: int = 0,
) -> dict[str, Any]:
    args = {"site": _site_ref(db, user, site_id, site_name)}
    if turbine_class_id:
        args["turbine_class_id"] = turbine_class_id
    if count:
        args["count"] = count
    return _design(db, user, "create_site_variant", args)


def merge_sites(
    db: Any, user: User, sites: list[str] | None = None, turbine_class_id: str = ""
) -> dict[str, Any]:
    args: dict[str, Any] = {"sites": list(sites or [])}
    if turbine_class_id:
        args["turbine_class_id"] = turbine_class_id
    return _design(db, user, "merge_sites", args)


def propose_delete_site(
    db: Any, user: User, site_id: str = "", site_name: str = ""
) -> dict[str, Any]:
    site = _site_ref(db, user, site_id, site_name)
    return _design(db, user, "propose_delete_site", {"site": site})


TOOLS: dict[str, Callable[..., dict[str, Any]]] = {
    "list_sites": list_sites,
    "site_resource": site_resource,
    "estimate_yield": estimate_yield,
    "site_finance": site_finance,
    "forecast": forecast,
    "lake_climatology": lake_climatology,
    "lake_rank": lake_rank,
    "layout_conflicts": layout_conflicts,
    "search_docs": search_docs,
    "simulate_anomalies": simulate_anomalies,
    "suggest_locations": suggest_locations,
    "check_location": check_location,
    "suggest_site_changes": suggest_site_changes,
    "create_best_site": create_best_site,
    "create_site_variant": create_site_variant,
    "merge_sites": merge_sites,
    "propose_delete_site": propose_delete_site,
}


class ToolBox:
    """Runs tools for one user and records what happened. Create one per request."""

    def __init__(self, user_id: uuid.UUID, record: RunRecord | None = None) -> None:
        self.user_id = user_id
        self.record = record or RunRecord()

    def call(self, name: str, **args: Any) -> dict[str, Any]:
        func = TOOLS[name]
        try:
            with get_sessionmaker()() as db:
                user = db.get(User, self.user_id)
                if user is None:
                    raise AgentToolError("UNAUTHORIZED", "The calling user no longer exists.")
                result = func(db, user, **args)
        except AgentToolError as exc:
            self.record.add(name, False, exc.code)
            return {"status": "error", "error_code": exc.code, "message": exc.message}
        except AppError as exc:
            self.record.add(name, False, exc.code)
            return {"status": "error", "error_code": exc.code, "message": exc.message}
        except TypeError as exc:  # wrong arguments from the model
            self.record.add(name, False, "INVALID_INPUT")
            return {"status": "error", "error_code": "INVALID_INPUT", "message": str(exc)}
        action = result.pop(design_tools.ACTION_KEY, None) if isinstance(result, dict) else None
        if action is not None:
            self.record.actions.append(action)
        self.record.add(name, True, result=result)
        return {"status": "ok", **result}
