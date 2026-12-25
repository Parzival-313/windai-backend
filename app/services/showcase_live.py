"""Live facts for /docs, read from the running system: nothing here is typed in by hand.

A new block is one function in `BLOCKS`; the page shows it when a section names it in `visual`.
A block that fails is reported as not available and never breaks the page.
"""

import asyncio
import logging
import statistics
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import __version__
from app.core.config import get_settings
from app.models.doc_chunk import DocChunk
from app.models.showcase import ShowcaseView
from app.models.site import Site, Turbine
from app.models.turbine_class import TurbineClass
from app.models.user import User
from app.services import (
    chat_agents,
    demand_proof,
    demand_service,
    health_service,
    meter_service,
    wind_facts,
)
from app.services.showcase_service import DHAKA

logger = logging.getLogger(__name__)
CACHE_SECONDS = 20


class Traffic:
    """Requests since the server started. Counts and times only, never who asked."""

    def __init__(self) -> None:
        self.started = datetime.now(UTC)
        self.total = 0
        self.failed = 0
        self.recent: deque[float] = deque(maxlen=500)
        self._lock = threading.Lock()

    def add(self, status: int, ms: float) -> None:
        with self._lock:
            self.total += 1
            self.failed += status >= 500
            self.recent.append(ms)

    def summary(self) -> dict[str, Any]:
        with self._lock:
            times = sorted(self.recent)
            total, failed = self.total, self.failed
        return {
            "since": self.started.isoformat(),
            "requests": total,
            "serverErrors": failed,
            "medianMs": round(statistics.median(times), 1) if times else None,
            "p95Ms": round(times[int(0.95 * (len(times) - 1))], 1) if times else None,
        }


traffic = Traffic()


def _counts(app: FastAPI, db: Session) -> dict[str, Any]:
    turbine_mw = db.scalar(
        select(func.sum(TurbineClass.rated_kw))
        .select_from(Turbine)
        .join(Site, Turbine.site_id == Site.id)
        .join(TurbineClass, Site.turbine_class_id == TurbineClass.id)
    )
    return {
        "users": db.scalar(select(func.count()).select_from(User)) or 0,
        "sites": db.scalar(select(func.count()).select_from(Site)) or 0,
        "turbines": db.scalar(select(func.count()).select_from(Turbine)) or 0,
        "plannedMw": round(float(turbine_mw or 0) / 1000),
        "knowledgeChunks": db.scalar(select(func.count()).select_from(DocChunk)) or 0,
    }


def _api(app: FastAPI, db: Session) -> dict[str, Any]:
    rows = []
    for path, methods in app.openapi()["paths"].items():
        for method, op in methods.items():
            rows.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "summary": op.get("summary", ""),
                    "group": (op.get("tags") or ["other"])[0],
                    "auth": bool(op.get("security")),
                }
            )
    return {"endpoints": rows, "count": len(rows)}


def _mcp(app: FastAPI, db: Session) -> dict[str, Any]:
    from app import mcp_server
    from app.mcp_servers import SERVERS

    async def read() -> list[dict[str, Any]]:
        out = []
        for path, server in ((mcp_server.MCP_PATH, mcp_server.mcp), *SERVERS):
            tools = [t.name for t in await server.list_tools()]
            out.append({"path": path, "name": server.name, "tools": tools})
        return out

    servers = asyncio.run(read())
    return {"servers": servers, "count": sum(len(s["tools"]) for s in servers)}


def _agents(app: FastAPI, db: Session) -> dict[str, Any]:
    return {
        "agents": [
            {"name": a.label, "does": a.routes, "tools": list(a.tools)}
            for a in chat_agents.AGENTS.values()
        ],
        "models": list(get_settings().groq_models),
    }


def _health(app: FastAPI, db: Session) -> dict[str, Any]:
    from app.graph import client as graph_client
    from app.lake import reader as lake_reader

    s = get_settings()
    return {
        "parts": {
            "Database": health_service.check_db(),
            "Cache": health_service.check_redis(),
            "AI chat": "ok" if s.groq_api_key and s.groq_models else "not_configured",
            "Document search": "ok" if s.gemini_api_key else "not_configured",
            "Data lake": lake_reader.status(),
            "Knowledge graph": graph_client.status(),
        },
        "version": __version__,
        "schema": db.scalar(text("SELECT version_num FROM alembic_version")),
        **traffic.summary(),
    }


# (name, group, the path that must exist, the health part it needs)
_FEATURES = (
    ("Best-site search in the Bay of Bengal", "Find", "/api/v1/site-design/suggestions", None),
    ("Sea Atlas: build order, wind partners, zones", "Find", "/api/v1/site-design/atlas", None),
    ("Opportunity map and site scores", "Find", "/api/v1/site-design/heatmap", None),
    ("Global Wind Atlas map layer", "Find", "/api/v1/wind-map/gwa", None),
    ("Wind and yearly energy of a site", "Estimate", "/api/v1/sites/{site_id}/yield", None),
    ("AI correction with a range", "Estimate", "/api/v1/sites/{site_id}/yield/ml", None),
    ("Wind forecast for 1 to 3 days", "Estimate", "/api/v1/sites/{site_id}/forecast", None),
    ("Virtual wind plant: layout, energy, cost", "Design", "/api/v1/site-design/plant", None),
    ("Turbine layout", "Design", "/api/v1/sites/{site_id}/layout/generate", None),
    ("What-if: other turbines or numbers", "Design", "/api/v1/sites/{site_id}/what-if", None),
    ("Cost per unit, NPV and IRR in BDT", "Money", "/api/v1/sites/{site_id}/financials", None),
    ("Demand planner: a simulation, the government decides", "Plan", "/api/v1/demand/plan", None),
    ("AI agents that act on the dashboard", "AI", "/api/v1/chat/stream", "AI chat"),
    ("AI insight for each report page", "AI", "/api/v1/sites/{site_id}/insight", "AI chat"),
    ("Site advisor in five steps", "AI", "/api/v1/advisor", "AI chat"),
    ("Answers from our own documents", "AI", "/api/v1/docs/search", "Document search"),
    ("Turbine fault lab (simulated)", "Lab", "/api/v1/sites/{site_id}/anomaly-lab", None),
    ("Data lake with history", "Data", "/api/v1/analytics/query", "Data lake"),
    ("Tools for other AI assistants (MCP)", "Data", None, None),
    ("Graph of sites and turbines", "Data", None, "Knowledge graph"),
)


def _features(app: FastAPI, db: Session) -> dict[str, Any]:
    paths = set(app.openapi()["paths"])
    parts = _health(app, db)["parts"]
    rows = []
    for name, group, path, part in _FEATURES:
        if path and path not in paths:
            status, why = "missing", "Not on this server"
        elif part and parts.get(part) != "ok":
            status, why = "off", f"{part}: not switched on here"
        else:
            status, why = "live", ""
        rows.append({"name": name, "group": group, "status": status, "why": why})
    return {"features": rows, "live": sum(r["status"] == "live" for r in rows)}


def _views(app: FastAPI, db: Session) -> dict[str, Any]:
    since = datetime.now(DHAKA).date() - timedelta(days=13)
    rows = db.execute(
        select(ShowcaseView.day, ShowcaseView.views)
        .where(ShowcaseView.day >= since)
        .order_by(ShowcaseView.day)
    )
    return {
        "days": [{"day": d.isoformat(), "views": v} for d, v in rows],
        "total": db.scalar(select(func.sum(ShowcaseView.views))) or 0,
    }


def _wind(app: FastAPI, db: Session) -> dict[str, Any]:
    return wind_facts.facts(db)


def _grid(app: FastAPI, db: Session) -> dict[str, Any]:
    result = demand_service.default_backtest()
    alone = {k: v for k, v in result.items() if k != "daily"}
    alone["worstRiseMw"] = -min(x["peakCutMw"] for x in result["daily"])
    return {
        "year": demand_proof.saved(),
        "alone": alone,
        "picture": demand_service.year_picture(),
        "business": demand_service.assumptions()["business"],
        "facts": demand_service.facts(),
    }


BLOCKS: dict[str, Callable[[FastAPI, Session], dict[str, Any]]] = {
    "counts": _counts,
    "api": _api,
    "mcp": _mcp,
    "agents": _agents,
    "health": _health,
    "features": _features,
    "views": _views,
    "wind": _wind,
    "grid": _grid,
}


def _day(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d.day} {d:%B %Y}"


def _wind_values(w: dict[str, Any]) -> dict[str, str]:
    check, area, example, error = w["check"], w["area"], w["example"], w["error"]
    ours, base, plant = check["ours"], example["cases"][0], check["plant"]
    money, site = example["assumptions"], example["yield"]
    plant_mw_bdt = plant["costMillionUsd"] * plant["bdtPerUsd"] / plant["capacityMw"]
    tariff = plant["tariffUsdPerKwh"] * plant["bdtPerUsd"]
    open_gw = area["counts"]["open"] * area["blockMw"] / 1000
    sea = demand_service.facts()
    sea_price = sea["seaFarmUsdBillion"] / sea["seaFarmMw"] * 1000  # billion dollars for each GW
    made = check["measured"]
    gap = (plant["expectedGwhPerYear"] - made["gwhPerYear"]) * tariff  # million BDT
    return {
        "w.gapMillion": f"{round(gap, -1):,.0f}",
        "w.realPct": f"{check['realPct']}",
        "w.expectedPct": f"{check['expectedPct']}",
        "w.shortfallPct": str(check["shortfallPct"]),
        "w.realGwh": f"{check['measured']['gwhPerYear']:.0f}",
        "w.expectedGwh": f"{plant['expectedGwhPerYear']:.0f}",
        "w.logDays": str(made["days"]),
        "w.logLeftOut": str(made["daysLeftOut"]),
        "w.logFrom": _day(made["from"]),
        "w.logTo": _day(made["to"]),
        "w.logHours": f"{made['hours']:,}",
        "w.logMwh": f"{made['mwh']:,}",
        "w.realMw": f"{made['meanMw']:.2f}",
        "w.realGwh1": f"{made['gwhPerYear']:.1f}",
        "w.expectedGwh1": f"{plant['expectedGwhPerYear']:.1f}",
        "w.gapGwh": f"{plant['expectedGwhPerYear'] - made['gwhPerYear']:.1f}",
        "w.bdtPerUsd": f"{plant['bdtPerUsd']}",
        "w.reportedGwhTwoYears": str(plant["reportedGwhTwoYears"]),
        "w.reportedGwh": str(check["reportedGwhPerYear"]),
        "w.reportedLessPct": str(check["reportedLessPct"]),
        "w.otherPlanPct": str(plant["otherPlanCfPct"]),
        "w.otherPlanGwh": str(check["otherPlanGwhPerYear"]),
        "w.otherLessPct": str(check["otherLessPct"]),
        "w.zeroHoursPct": str(check["measured"]["zeroHoursPct"]),
        "w.physicsPct": f"{ours['physicsPct']}",
        "w.aiPct": f"{ours['aiPct']}",
        "w.lowPct": f"{ours['lowPct']}",
        "w.highPct": f"{ours['highPct']}",
        "w.oursOffPoints": f"{abs(ours['aiPct'] - check['realPct']):.0f}",
        "w.planOffPoints": f"{abs(check['expectedPct'] - check['realPct']):.0f}",
        "w.cells": f"{area['cells']:,}",
        "w.open": f"{area['counts']['open']:,}",
        "w.openPct": str(area["openPct"]),
        "w.openGw": f"{open_gw:.0f}",
        "w.openBillion": f"{round(open_gw * sea_price, -1):.0f}",
        "w.deep": f"{area['counts']['too deep']:,}",
        "w.tenGwGwh": f"{area['plan'][-1]['gwh']:,}",
        "w.tenGwPct": str(area["tenGwPct"]),
        "w.farms": str(error["farms"]),
        "w.errorPhysics": f"{error['physicsPoints']}",
        "w.errorAi": f"{error['aiPoints']}",
        "w.errorCutPct": str(error["cutPct"]),
        "w.exWind": f"{site['windMs']:.2f}",
        "w.exPhysicsMwh": f"{site['physicsMwh']:,.0f}",
        "w.exAiMwh": f"{site['aiMwh']:,.0f}",
        "w.exPhysicsLcoe": f"{base['physicsLcoe'] / 1000:.1f}",
        "w.exAiLcoe": f"{base['aiLcoe'] / 1000:.1f}",
        "w.exPhysicsIrr": f"{base['physicsIrrPct']}",
        "w.exAiIrr": f"{base['aiIrrPct']}",
        "w.capexMillion": f"{money['capex_bdt_per_mw'] / 1e6:.0f}",
        "w.opexMillion": f"{money['fixed_opex_bdt_per_mw_year'] / 1e6:.1f}",
        "w.tariff": f"{money['tariff_bdt_per_mwh'] / 1000:.0f}",
        "w.discountPct": f"{100 * money['discount_rate']:.0f}",
        "w.years": str(money["project_life_years"]),
        "w.degradationPct": f"{100 * money['degradation_per_year']:.1f}",
        "w.plantCapexMillion": f"{plant_mw_bdt:.0f}",
        "w.plantTariff": f"{tariff:.1f}",
    }


BURNT = ("gas", "coal", "liquid")
RENEW = ("hydro", "solar", "wind")


def _clock(hours: list[float]) -> str:
    """The hour of the day with the highest value, as people say it."""
    h = hours.index(max(hours))
    return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"


def _meter_values() -> dict[str, str]:
    """The planner for one site: results on 45 meters it had never seen."""
    t, a = meter_service.tested(), demand_service.assumptions()
    ten, more, miss = t["chosen10"], t["chosen30"], t["missPct"]
    plan = next(x for x in a["business"]["plans"] if x["name"] == "Professional")
    fee = plan["usdPerMonth"] * a["programme"]["bdtPerUsd"]["value"]
    return {
        "g.mTaught": str(t["taught"]),
        "g.mUnseen": str(t["unseen"]),
        "g.mBest": str(t["aiBestOn"]),
        "g.mDays": str(t["daysEach"]),
        "g.mAi": str(miss["ai"]),
        "g.mSeven": str(miss["sevenDays"]),
        "g.mYesterday": str(miss["yesterday"]),
        "g.mFour": str(miss["fourWeeks"]),
        "g.mWeek": str(miss["week"]),
        "g.mSteelAi": f"{t['factoryMissPct']['ai']:.0f}",
        "g.mSteelFour": f"{t['factoryMissPct']['fourWeeks']:.0f}",
        "g.mSteelChosen": f"{t['factoryMissPct']['chosen']:.0f}",
        "g.mKw": str(t["medianKw"]),
        "g.mSaved": f"{round(ten['savedMonthBdt'], -3):,}",
        "g.mSavedPct": f"{ten['savedPct']:.0f}",
        "g.mSavedMore": f"{round(more['savedMonthBdt'], -3):,}",
        "g.mSavedMorePct": f"{more['savedPct']:.0f}",
        "g.mAbove": f"{ten['daysAbovePerYear']:.0f}",
        "g.mAboveMore": f"{more['daysAbovePerYear']:.0f}",
        "g.mAboveYesterday": f"{t['yesterday30']['daysAbovePerYear']:.0f}",
        "g.mPerMw": f"{1000 / ten['movedMostKw']:.0f}",
        "g.mFee": f"{round(fee, -2):,.0f}",
        "g.mSmallest": f"{round(fee / (ten['savedMonthBdt'] / t['medianKw']), -1):.0f}",
    }


def _pct(year: dict[str, Any], way: str) -> str:
    """Power cuts avoided if oil plants have no spare power."""
    return f"{100 * year['noSpareOilGwh'][way] / year['outageGwh']:.1f}"


def _zone_values(year: dict[str, Any]) -> dict[str, str]:
    """Power cuts by zone, and the AI as the guard against false data."""
    z, ways = year["zones"], year["guard"]["ways"]
    worst = max(z["zones"], key=lambda v: v["cutOfOwnPct"])
    capital = next(v for v in z["zones"] if v["name"] == "Dhaka")
    out = {
        "g.zWorst": worst["name"],
        "g.zWorstCut": f"{worst['cutOfOwnPct']}",
        "g.zWorstUse": f"{worst['demandSharePct']}",
        "g.zWorstShare": f"{worst['cutSharePct']:.0f}",
        "g.zDhakaCut": f"{capital['cutOfOwnPct']}",
        "g.zCutDays": str(z["cutDays"]),
        "g.zTo": _day(z["to"]),
        "g.zSame": str(z["sameAsLog"]),
        "g.zFree": f"{z['eveningCutsEndedPct']['free']:.0f}",
        "g.zEven": f"{z['eveningCutsEndedPct']['even']:.0f}",
        "g.zFirst": f"{z['eveningCutsEndedPct']['worstFirst']:.0f}",
        "g.zEvenLeft": str(z["leftPct"]["even"]),
        "g.zFirstLeft": str(z["leftPct"]["worstFirst"]),
        "g.guardAi": str(min(ways["ai"]["wholeDay15"], ways["ai"]["wholeDayLow15"])),
        "g.guardAiHigh": str(ways["ai"]["wholeDay15"]),
        "g.guardFalse": str(max(w["falseAlarms"] for w in ways.values())),
        "g.guardFalseLow": str(min(w["falseAlarms"] for w in ways.values())),
        "g.worthTablePct": str(year["timetableWorth"]["ofDailyPlanPct"]),
        "g.worthTableAdds": f"{year['timetableWorth']['bdtPerYear'] / 1e9:.1f}",
        "g.worthDailyAdds": f"{year['timetableWorth']['dailyPlanAddsBdtPerYear'] / 1e9:.2f}",
        "g.mixDays": str(year["timetableWorth"]["mixDays"]),
        "g.mixPeak": str(year["methods"]["mix"]["peakCutMw"]),
        "g.carefulTablePeak": str(year["methods"]["carefulTable"]["peakCutMw"]),
        "g.carefulTablePct": str(year["methods"]["carefulTable"]["outageAvoidedPct"]),
        "g.strictCarefulTablePct": _pct(year, "carefulTable"),
        "g.dearGasPayback": f"{year['economics']['movePaybackDearGasYears']:.0f}",
    }
    for i, x in enumerate(year["falseDays"], 1):
        out |= {
            f"g.false{i}Seen": str(x["noticedPct"]),
            f"g.false{i}Left": str(x["daysNotNoticed"]),
            f"g.false{i}Peak": str(x["peakCutMw"]),
            f"g.false{i}Worse": str(x["worsePeakDays"]),
        }
    for name, key in (
        ("Ai", "ai"), ("Week", "week"), ("Yesterday", "yesterday"), ("Formula", "formula"),
        ("FormulaStrict", "formulaStrict"),
    ):  # fmt: skip
        out[f"g.guard{name}Low"] = str(ways[key]["wholeDayLow15"])
        out[f"g.guard{name}False"] = str(ways[key]["falseAlarms"])
        if key != "ai":
            out[f"g.guard{name}"] = str(ways[key]["wholeDay15"])
    return out


def _grid_values(g: dict[str, Any]) -> dict[str, str]:
    year, alone = g["year"], g["alone"]
    m, e, check = year["methods"], year["economics"], year["dataCheck"]
    a = demand_service.assumptions()
    tested, strict = year["drillsAllYear"], year["noSpareOilGwh"]
    drills_ok, drills_all = sum(tested["stopped"].values()), tested["days"] * len(tested["stopped"])
    billion = {
        "windBuild": e["windBuildBdt"],
        "windRun": e["windRunBdtPerYear"],
        "windValue": e["windValueBdtPerYear"],
        "moveSetup": e["moveSetupBdt"],
        "moveRun": e["moveRunBdtPerYear"],
        "moveValue": e["moveExtraValueBdtPerYear"],
        "bothValue": e["bothValueBdtPerYear"],
        "bothCost": e["windBuildBdt"] + e["moveSetupBdt"],
        "moveFuel": -m["move"]["fuelSavedBdt"],
    }
    out = {f"g.{k}Billion": f"{v / 1e9:,.1f}" for k, v in billion.items()}
    for name, x in m.items():
        out |= {
            f"g.{name}Pct": f"{x['outageAvoidedPct']:.0f}",
            f"g.{name}Gwh": f"{x['outageAvoidedGwh']:,.0f}",
            f"g.{name}Peak": f"{x['peakCutMw']:,}",
            f"g.{name}Worse": str(x["worsePeakDays"]),
            f"g.{name}FuelBillion": f"{x['fuelSavedBdt'] / 1e9:,.1f}",
            f"g.{name}Co2": f"{abs(x['co2AvoidedT']) / 1000:,.0f},000",
        }
    ways = {
        "alone": "plan", "aloneRule": "rule", "alonePerfect": "perfect",
        "aloneYesterday": "yesterday", "aloneWeek": "week",
        "aloneTable": "timetable", "aloneBestTable": "bestTimetable",
    }  # fmt: skip
    for name, key in ways.items():
        x = alone["methods"][key]
        out |= {
            f"g.{name}Peak": f"{x['peakCutMw']:,}",
            f"g.{name}Gwh": f"{x['outageAvoidedGwh']:,.0f}",
            f"g.{name}Pct": f"{100 * x['outageAvoidedGwh'] / x['outageGwh']:.0f}",
            f"g.{name}Worse": str(x["worsePeakDays"]),
            f"g.{name}FuelBillion": f"{-x['fuelSavedBdt'] / 1e9:,.1f}",
            f"g.{name}Co2": f"{-x['co2AvoidedT'] / 1000:,.0f},000",
        }
    for name, x in alone["otherGroups"].items():
        out |= {
            f"g.{name}GroupPeak": f"{x['peakCutMw']:,}",
            f"g.{name}GroupGwh": f"{x['outageAvoidedGwh']:,.0f}",
        }
    return (
        out
        | _zone_values(year)
        | {
            "g.aloneOutageGwh": f"{alone['methods']['plan']['outageGwh']:,.0f}",
            "g.days": str(year["days"]),
            "g.windMw": f"{year['windMw']:,}",
            "g.windAvoidedGwh": f"{m['wind']['outageAvoidedGwh']:,.0f}",
            "g.windSharePct": f"{year['windSharePct']}",
            "g.windMiss": f"{year['windMissPoints']}",
            "g.outageGwh": f"{year['outageGwh']:,.0f}",
            "g.cutDays": str(alone["cutDays"]),
            "g.planAddsGwh": f"{m['both']['outageAvoidedGwh'] - m['wind']['outageAvoidedGwh']:.0f}",
            **{
                f"g.save{c['key'].capitalize()}": f"{1000 * (c['peak'] - c['offPeak']):,.0f}"
                for c in a["tariffs"]["classes"]
            },
            "g.strictMoveGwh": f"{-strict['move']:,.0f}",
            "g.strictBothPct": f"{100 * strict['both'] / year['outageGwh']:.0f}",
            "g.strictTablePct": f"{100 * strict['timetable'] / year['outageGwh']:.0f}",
            "g.strictCarefulPct": f"{100 * strict['careful'] / year['outageGwh']:.0f}",
            "g.carefulPct": f"{m['careful']['outageAvoidedPct']:.0f}",
            "g.carefulPeak": f"{m['careful']['peakCutMw']:,}",
            "g.windTableGwh": f"{m['timetable']['outageAvoidedGwh']:,.0f}",
            "g.windTablePct": f"{m['timetable']['outageAvoidedPct']:.0f}",
            "g.windTablePeak": f"{m['timetable']['peakCutMw']:,}",
            "g.windTableWorse": str(m["timetable"]["worsePeakDays"]),
            "g.windTableFuelBillion": f"{m['timetable']['fuelSavedBdt'] / 1e9:,.1f}",
            "g.windTableCo2": f"{round(m['timetable']['co2AvoidedT'], -3):,}",
            "g.fiveMiss": str(year["madeAtEight"]["missPctAtFive"]),
            "g.idleDays": str(year["carefulPlan"]["idleDays"]),
            "g.eightMiss": str(year["madeAtEight"]["missPct"]),
            "g.midnightMiss": str(year["madeAtEight"]["missPctAtMidnight"]),
            "g.eightPeak": f"{m['early']['peakCutMw']:,}",
            "g.setupBillion": f"{e['moveSetupBdt'] / 1e9:.0f}",
            "g.windBetterFuelBillion": f"{m['betterRule']['fuelSavedBdt'] / 1e9:,.1f}",
            "g.windBetterCo2": f"{round(m['betterRule']['co2AvoidedT'], -3):,}",
            "g.windWeekFuelBillion": f"{m['week']['fuelSavedBdt'] / 1e9:,.1f}",
            "g.windWeekCo2": f"{round(m['week']['co2AvoidedT'], -3):,}",
            "g.windBetterPeak": f"{m['betterRule']['peakCutMw']:,}",
            "g.windBetterWorse": str(m["betterRule"]["worsePeakDays"]),
            "g.windBetterGwh": f"{m['betterRule']['outageAvoidedGwh']:,.0f}",
            "g.windBetterPct": f"{m['betterRule']['outageAvoidedPct']:.0f}",
            "g.topBefore": f"{year['highestHourMw']['before']:,}",
            "g.topWind": f"{year['highestHourMw']['wind']:,}",
            "g.topBoth": f"{year['highestHourMw']['both']:,}",
            "g.weekMiss": f"{alone['weekMapePct']:.1f}",
            "g.windWeekPeak": f"{m['week']['peakCutMw']:,}",
            "g.windWeekGwh": f"{m['week']['outageAvoidedGwh']:,.0f}",
            "g.windWeekPct": f"{m['week']['outageAvoidedPct']:.0f}",
            "g.windWeekWorse": str(m["week"]["worsePeakDays"]),
            "g.betterRulePeak": f"{alone['methods']['betterRule']['peakCutMw']:,}",
            "g.betterRuleGwh": f"{alone['methods']['betterRule']['outageAvoidedGwh']:,.0f}",
            "g.betterRuleWorse": str(alone["methods"]["betterRule"]["worsePeakDays"]),
            "g.realHigher": str(alone["realDay"]["higherPeak"]),
            "g.stopDays": str(alone["stopDuringDay"]["days"]),
            "g.stopWorse": str(alone["stopDuringDay"]["higherPeak"]),
            "g.stopSteeper": str(alone["stopDuringDay"]["steeper"]),
            "g.stopPeak": str(alone["stopDuringDay"]["peakCutMw"]),
            "g.stopWithout": str(alone["methods"]["plan"]["peakCutMw"]),
            "g.realWorstRise": str(alone["worstRiseMw"]),
            "g.realSteeper": str(alone["realDay"]["steeper"]),
            "g.drillsAll": f"{drills_all:,}",
            "g.drillsStopped": f"{drills_ok:,}",
            "g.drillsMissed": str(drills_all - drills_ok),
            "g.windTarget": f"{g['facts']['windTargetMw']:,}",
            "g.windToday": str(g["facts"]["windTodayMw"]),
            "g.peakHour": _clock(alone["profile"]["usage"]),
            "g.canMoveLow": f"{min(x['canMoveMw'] for x in alone['months']):,}",
            "g.roomForUsers": f"{alone['economics']['roomForUsersBdtPerKwh']:.1f}",
            "g.betterDays": str(alone["betterThanRuleDays"]),
            "g.alonePeakPct": f"{alone['peakCutPct']:.0f}",
            "g.logDays": str(alone["days"]),
            "g.lowPct": f"{year['range']['outageAvoidedPct'][0]:.0f}",
            "g.highPct": f"{year['range']['outageAvoidedPct'][1]:.0f}",
            "g.lowPeak": f"{year['range']['peakCutMw'][0]:,.0f}",
            "g.highPeak": f"{year['range']['peakCutMw'][1]:,.0f}",
            "g.forecastMiss": f"{alone['forecastMapePct']:.1f}",
            "g.yesterdayMiss": f"{alone['yesterdayMapePct']:.1f}",
            "g.enabledMw": f"{e['enabledMw']:,}",
            "g.windPayback": f"{e['windPaybackYears']:.0f}",
            "g.movePayback": f"{e['movePaybackYears']:.0f}",
            "g.movePaybackLow": f"{alone['economics']['paybackLowYears']}",
            "g.movePaybackHigh": f"{alone['economics']['paybackHighYears']}",
            "g.bothPayback": f"{e['bothPaybackYears']:.0f}",
            "g.kwYear": f"{e['managedBdtPerKwYear']:,}",
            "g.kwhMoved": f"{e['managedBdtPerKwhMoved']:.1f}",
            "g.kwhCut": f"{e['managedBdtPerKwhCutAvoided']:.0f}",
            "g.kwhCutFuel": f"{e['movedFuelBdtPerKwhCutAvoided']:.0f}",
            "g.oilPrice": f"{a['fuel']['oilBdtPerKwh']['value']:.0f}",
            "g.fee": f"{e['feeBdtPerKwYear']:,}",
            "g.ownCost": f"{e['ownCostBdtPerKwYear']:,}",
            "g.breakEven": str(e["breakEvenMw"]),
            "g.feeShare": f"{e['feeShareOfValuePct']:.0f}",
            "g.usd100mMw": f"{e['usd100mManagedMw']:,}",
            "g.mixTotalMillion": f"{sum(e['usd100mMix'].values()) / 1e6:,.0f}",
            "g.burntPct": f"{sum(g['picture']['perThousand'][k] for k in BURNT) / 10:.0f}",
            "g.renewPct": f"{sum(g['picture']['perThousand'][k] for k in RENEW) / 10:.0f}",
            "g.held": str(check["daysHeld"]),
            "g.caught10": str(check["caughtPct"]["oneHour10"]),
            "g.caughtTwo15": str(check["caughtPct"]["twoHours15"]),
            "g.caught15": str(check["caughtPct"]["oneHour15"]),
            "g.caughtDay15": str(check["caughtPct"]["wholeDay15"]),
            "g.caughtDayLow15": str(check["caughtPct"]["wholeDayLow15"]),
            "g.caughtDay": str(check["caughtPct"]["wholeDay30"]),
            "g.unusualDays": str(year["unusualDays"]["days"]),
            "g.unusualMiss": str(year["unusualDays"]["missPct"]),
            "g.unusualWeekMiss": str(year["unusualDays"]["weekMissPct"]),
            "g.unusualFormulaMiss": str(year["unusualDays"]["formulaMissPct"]),
            "g.unusualYesterdayMiss": str(year["unusualDays"]["yesterdayMissPct"]),
            "g.unusualYesterday": f"{year['unusualDays']['peakCutMw']['yesterday']:,}",
            **{
                f"g.cut{who.title()}{price}": f"{years:.0f}" if years else "Never"
                for who in ("normal", "careful", "wind")
                for price, years in year["cutPrice"][who]["paybackYears"].items()
            },
            **{
                f"g.spare{who.title()}{price}": str(years)
                for who in ("normal", "careful")
                for price, years in year["cutPrice"]["spareOil"][who].items()
            },
            "g.countOurs": f"{year['outsideCheck']['oursGwh']:,.1f}",
            "g.countTheirs": f"{year['outsideCheck']['theirsGwh']:,.1f}",
            "g.cutLimit": str(year["cutPrice"]["normal"]["noGainAboveBdt"]),
            "g.cutLimitCareful": str(year["cutPrice"]["careful"]["noGainAboveBdt"]),
            **{
                f"g.worth{name}": f"{year['methods'][k]['valueBdt'] / 1e9:.1f}"
                for name, k in (("Plan", "both"), ("Table", "timetable"), ("Rule", "betterRule"))
            },
            **{
                f"g.unusual{name}": f"{year['unusualDays']['peakCutMw'][k]:,}"
                for name, k in (("Both", "both"), ("Week", "week"), ("Table", "timetable"))
            },
            "g.carefulPayback": f"{year['carefulPlan']['paybackYears']:.0f}",
            "g.smaller": str(year["plansMadeSmaller"]),
            "g.octWind": f"{year['months'][9]['windAvoidedGwh']:.0f}",
            "g.octBoth": f"{year['months'][9]['bothAvoidedGwh']:.0f}",
        }
    )


def _safe_values(blocks: dict[str, Any]) -> dict[str, str]:
    """A block whose numbers cannot be written as text counts as broken, not the whole page."""
    out: dict[str, str] = {}
    for name in blocks:
        try:
            out |= _values({name: blocks[name]})
        except Exception as exc:  # noqa: BLE001
            logger.warning("showcase values failed", extra={"block": name, "error": str(exc)[:200]})
            blocks[name] = None
    return out


def _values(b: dict[str, Any]) -> dict[str, str]:
    """Numbers that the text may use as {{name}}."""
    out: dict[str, str] = {}
    if c := b.get("counts"):
        out |= {f"live.{k}": f"{v:,}" for k, v in c.items()}
    if a := b.get("api"):
        out["live.endpoints"] = str(a["count"])
    if m := b.get("mcp"):
        out |= {"live.mcpTools": str(m["count"]), "live.mcpServers": str(len(m["servers"]))}
    if g := b.get("agents"):
        out["live.agents"] = str(len(g["agents"]))
    if h := b.get("health"):
        out |= {"live.version": h["version"], "live.schema": str(h["schema"])}
    if w := b.get("wind"):
        out |= _wind_values(w)
    if grid := b.get("grid"):
        out |= _grid_values(grid) | _meter_values()
    return out


_cache: tuple[float, dict[str, Any]] | None = None
_lock = threading.Lock()


def collect(app: FastAPI, db: Session) -> dict[str, Any]:
    """All blocks, at most CACHE_SECONDS old, with the time they were read."""
    global _cache
    with _lock:
        if _cache and time.monotonic() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
        blocks: dict[str, Any] = {}
        for name, read in BLOCKS.items():
            try:
                blocks[name] = read(app, db)
            except Exception as exc:  # noqa: BLE001 - one broken block must not close the page
                db.rollback()
                logger.warning(
                    "showcase block failed", extra={"block": name, "error": str(exc)[:200]}
                )
                blocks[name] = None
        values = _safe_values(blocks)
        live = {"readAt": datetime.now(UTC).isoformat(), **blocks, "values": values}
        _cache = (time.monotonic(), live)
        return live


def forget() -> None:
    global _cache
    _cache = None
