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
from app.services import chat_agents, demand_service, health_service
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
    ("Demand forecast for tomorrow's grid", "Demand response", "/api/v1/demand/plan", None),
    ("Load-shifting plan with safety checks", "Demand response", "/api/v1/demand/plan", None),
    ("Proof on every day of 2026", "Demand response", "/api/v1/demand/backtest", None),
    ("AI agent team that acts on the dashboard", "AI", "/api/v1/chat/stream", "AI chat"),
    (
        "Best-site search in the Bay of Bengal",
        "Wind planning",
        "/api/v1/site-design/suggestions",
        None,
    ),
    ("Sea Atlas of the study area", "Wind planning", "/api/v1/site-design/atlas", None),
    ("Wind resource and energy yield", "Wind planning", "/api/v1/sites/{site_id}/yield", None),
    ("Cost, NPV and payback", "Finance", "/api/v1/sites/{site_id}/financials", None),
    ("Short-term wind forecast", "Wind planning", "/api/v1/sites/{site_id}/forecast", None),
    ("Answers from our own documents", "AI", "/api/v1/docs/search", "Document search"),
    ("Tools for other AI assistants (MCP)", "Integration", None, None),
    ("Graph of sites and turbines", "Integration", None, "Knowledge graph"),
    ("Data lake with history", "Integration", None, "Data lake"),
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


def _demand(app: FastAPI, db: Session) -> dict[str, Any]:
    out = {k: v for k, v in demand_service.default_backtest().items() if k != "daily"}
    out["model"] = {
        k: demand_service.model()[k] for k in ("trainedOn", "chosen", "test", "net_share")
    }
    return out


BLOCKS: dict[str, Callable[[FastAPI, Session], dict[str, Any]]] = {
    "counts": _counts,
    "api": _api,
    "mcp": _mcp,
    "agents": _agents,
    "health": _health,
    "features": _features,
    "views": _views,
    "demand": _demand,
}


def _bn(v: float) -> str:
    return f"{v / 1e9:.1f} billion"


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
    if d := b.get("demand"):
        ours, rule, eco, test = (
            d["methods"]["plan"],
            d["methods"]["rule"],
            d["economics"],
            d["model"]["test"],
        )
        evening, dawn = max(d["profile"]["oil"]), min(d["profile"]["oil"])
        out |= {
            "dr.days": str(d["days"]),
            "dr.cutDays": str(d["cutDays"]),
            "dr.bigCutDays": str(d["bigCutDays"]),
            "dr.errorPct": f"{d['forecastMapePct']:.1f}",
            "dr.yesterdayErrorPct": f"{d['yesterdayMapePct']:.1f}",
            "dr.errorCutPct": f"{100 * (1 - d['forecastMapePct'] / d['yesterdayMapePct']):.0f}",
            "dr.bandPct": f"{test['bandCoveragePct']:.0f}",
            "dr.trainDays": str(d["model"]["trainedOn"]["days"]),
            "dr.peakCutMw": f"{ours['peakCutMw']:,}",
            "dr.eveningCutMw": f"{ours['eveningCutMw']:,}",
            "dr.rulePeakCutMw": f"{rule['peakCutMw']:,}",
            "dr.ruleWorseDays": str(rule["worsePeakDays"]),
            "dr.worseDays": str(ours["worsePeakDays"]),
            "dr.outageGwh": f"{ours['outageGwh']:,.0f}",
            "dr.outageAvoidedGwh": f"{ours['outageAvoidedGwh']:,.0f}",
            "dr.outageAvoidedPct": f"{100 * ours['outageAvoidedGwh'] / ours['outageGwh']:.0f}",
            "dr.ruleOutageAvoidedGwh": f"{rule['outageAvoidedGwh']:,.0f}",
            "dr.extraFuelBdt": _bn(-ours["fuelSavedBdt"]),
            "dr.extraCo2Kt": f"{-ours['co2AvoidedT'] / 1000:,.0f}",
            "dr.valueBdt": _bn(eco["valueBdtPerYear"]),
            "dr.setupBdt": _bn(eco["setupBdt"]),
            "dr.runBdt": _bn(eco["runBdtPerYear"]),
            "dr.enabledMw": f"{eco['enabledMw']:,}",
            "dr.payback": str(eco["paybackYears"]),
            "dr.paybackLow": str(eco["paybackLowYears"]),
            "dr.paybackHigh": str(eco["paybackHighYears"]),
            "dr.oilEveningMw": f"{evening:,}",
            "dr.oilDawnMw": f"{dawn:,}",
        }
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
        live = {"readAt": datetime.now(UTC).isoformat(), **blocks, "values": _values(blocks)}
        _cache = (time.monotonic(), live)
        return live


def forget() -> None:
    global _cache
    _cache = None
