"""Facts about wind for /docs, computed from the app's own data and services.

- `plant_check`: the AEOLUS estimate for Cox's Bazar against what the real plant there produced;
- `study_area`: how much of the sea can be built on, and what the best places could make;
- `worked_example`: the 108 MW Cox's Bazar example with its nine money cases;
- `try_search`: the app's real site search, open to visitors because it saves nothing.
"""

import json
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy.orm import Session

from app.physics.aep import HOURS_PER_YEAR
from app.schemas.advisor import FinancialAssumptionsOverride
from app.schemas.site_design import SuggestIn, TryIn
from app.services import (
    advisor_insight,
    atlas_service,
    financial_service,
    ml_service,
    resource_service,
    site_design_service,
    turbine_service,
)
from app.services.study_grid import DATA

COX = (21.45, 91.98)
EXAMPLE = ("g36", 30)
WIND_COLUMN = "wind"
# Bangladesh's electricity in 2023-24, reported from BPDB's accounts: 95,996 million kWh.
# The Sea Atlas in the dashboard uses the same figure.
COUNTRY_GWH = 95_996


@lru_cache(maxsize=1)
def plant() -> dict[str, Any]:
    return json.loads((DATA / "cox_bazar_plant.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def measured() -> dict[str, Any]:
    """Output of Bangladesh's wind power in the operator's hourly log. Complete days only."""
    log = json.loads((DATA / "grid_log.json").read_text(encoding="utf-8"))
    col, start = log["columns"].index(WIND_COLUMN), date.fromisoformat(log["start"])
    days = [
        (start + timedelta(n), [h[col] for h in hours])
        for n, (ok, hours) in enumerate(zip(log["complete"], log["hours"], strict=True))
        if ok
    ]
    values = [v for _, day in days for v in day]
    months: dict[int, list[float]] = {m: [] for m in range(1, 13)}
    for d, day in days:
        months[d.month] += day
    mean = sum(values) / len(values)
    return {
        "from": days[0][0].isoformat(),
        "to": days[-1][0].isoformat(),
        "days": len(days),
        "meanMw": round(mean, 2),
        "gwhPerYear": round(mean * HOURS_PER_YEAR / 1000, 1),
        "zeroHoursPct": round(100 * sum(v == 0 for v in values) / len(values)),
        "monthMw": [round(sum(v) / len(v), 1) if v else None for v in months.values()],
    }


def _yield_at(db: Session, lat: float, lon: float, class_id: str, n: int) -> dict[str, float]:
    m = site_design_service.metrics_at(db, lat, lon, class_id, n)
    error = ml_service.load_ml_correction().loo_mae_cf
    return {
        "windMs": m.mean_ws_ms,
        "capacityMw": m.installed_capacity_mw,
        "physicsPct": round(100 * m.physics_cf, 1),
        "aiPct": round(100 * m.corrected_cf, 1),
        "lowPct": round(100 * max(0.0, m.corrected_cf - error), 1),
        "highPct": round(100 * min(1.0, m.corrected_cf + error), 1),
        "physicsMwh": m.physics_aep_mwh,
        "aiMwh": m.corrected_aep_mwh,
    }


def plant_check(db: Session) -> dict[str, Any]:
    """Our estimate never saw this plant: the AI correction was trained on US farms only."""
    p, real = plant(), measured()
    ours = _yield_at(db, *COX, *EXAMPLE)
    real_pct = round(100 * real["meanMw"] / p["capacityMw"], 1)
    expected_pct = round(
        100 * p["expectedGwhPerYear"] * 1000 / (p["capacityMw"] * HOURS_PER_YEAR), 1
    )
    return {
        "plant": p,
        "measured": real,
        "realPct": real_pct,
        "expectedPct": expected_pct,
        "ours": ours,
        "inside": ours["lowPct"] <= real_pct <= ours["highPct"],
        "shortfallPct": round(100 * (1 - real["gwhPerYear"] / p["expectedGwhPerYear"])),
    }


@lru_cache(maxsize=1)
def study_area() -> dict[str, Any]:
    a = json.loads(atlas_service.atlas_json())
    names = [a["blocks"][b] for b in a["block"]]
    counts = {k: names.count(k) for k in a["blocks"]}
    plan = []
    for farms in (1, 10, 20, 50, 100):
        cells = a["order"][:farms]
        gwh = sum(a["block_mw"] * HOURS_PER_YEAR / 1000 * a["cf_pct"][i] / 100 for i in cells)
        plan.append({"gw": farms * a["block_mw"] / 1000, "gwh": round(gwh)})
    return {
        "cells": len(names),
        "counts": counts,
        "blockMw": a["block_mw"],
        "openPct": round(100 * counts["open"] / len(names)),
        "zones": a["zones"],
        "plan": plan,
        "tenGwPct": round(100 * plan[-1]["gwh"] / COUNTRY_GWH),
    }


def worked_example(db: Session) -> dict[str, Any]:
    class_id, n = EXAMPLE
    y = _yield_at(db, *COX, class_id, n)
    facts = advisor_insight.financial_facts(
        {
            "name": "Cox's Bazar",
            "technical": {
                "physics": {
                    "aep_mwh": y["physicsMwh"],
                    "n_turbines": n,
                    "rated_power_kw": turbine_service.get_class(db, class_id).rated_kw,
                },
                "ml": {"aep_mwh": y["aiMwh"]},
            },
        },
        None,
    )
    return {
        "yield": y,
        "assumptions": facts["assumptions"],
        "cases": [
            {
                "name": c["case"],
                "physicsLcoe": c["physics_lcoe_bdt_per_mwh"],
                "physicsIrrPct": c["physics_irr_pct"],
                "aiLcoe": c["ml_lcoe_bdt_per_mwh"],
                "aiIrrPct": c["ml_irr_pct"],
                "aiNpvBdt": c["ml_npv_bdt"],
            }
            for c in facts["cases"]
        ],
        "breakEven": {
            "physics": facts["physics_breakeven_tariff_bdt_per_mwh"],
            "ai": facts["ml_breakeven_tariff_bdt_per_mwh"],
        },
    }


NAMES = {"Cox Bazar": "Cox's Bazar", "Bob North": "Bay of Bengal, north"}


def _place_name(raw: str) -> str:
    name = raw.replace("_", " ").title()
    return NAMES.get(name, name)


def references() -> list[dict[str, Any]]:
    return [
        {
            "name": _place_name(r.name) if r.state == "BD" else r.name,
            "state": r.state,
            "windMs": round(r.mean_ws_ms, 2),
            "physicsPct": round(100 * r.physics_cf, 1),
            "measuredPct": None if r.actual_cf is None else round(100 * float(r.actual_cf), 1),
        }
        for r in sorted(resource_service.load_reference_sites(), key=lambda r: -r.mean_ws_ms)
    ]


def facts(db: Session) -> dict[str, Any]:
    model = ml_service.load_ml_correction()
    return {
        "check": plant_check(db),
        "area": study_area(),
        "example": worked_example(db),
        "references": references(),
        "error": {
            "farms": model.trained_on,
            "physicsPoints": round(100 * model.physics_mae_cf, 1),
            "aiPoints": round(100 * model.loo_mae_cf, 1),
            "cutPct": round(100 * (1 - model.loo_mae_cf / model.physics_mae_cf)),
        },
        "turbines": [
            {
                "id": c.id,
                "ratedMw": c.rated_kw / 1000,
                "rotorM": c.rotor_d_m,
                "hubM": c.hub_h_m,
            }
            for c in turbine_service.list_classes(db)
        ],
    }


@lru_cache(maxsize=1)
def _month_ms() -> dict[tuple[float, float], list[float]]:
    a = json.loads(atlas_service.atlas_json())
    return {
        (la, lo): [m[i] for m in a["month_ms"]]
        for i, (la, lo) in enumerate(zip(a["lat"], a["lon"], strict=True))
    }


def try_search(db: Session, q: TryIn) -> dict[str, Any]:
    """The same search the signed-in app and its AI agents use. Nothing is stored."""
    found = site_design_service.suggest_locations(
        db,
        None,
        SuggestIn(
            target_mw=q.target_mw,
            priority=q.priority,
            max_depth_m=q.max_depth_m,
            metric="physics_cf",
            limit=3,
        ),
    )
    price = FinancialAssumptionsOverride(
        capex_bdt_per_mw=q.capex_bdt_per_mw, tariff_bdt_per_mwh=q.tariff_bdt_per_mwh
    )
    places = []
    for c in found.candidates:
        rated = turbine_service.get_class(db, c.turbine_class_id).rated_kw
        money = financial_service.evaluate_site_financials(
            physics_aep_mwh=c.metrics.physics_aep_mwh,
            ml_aep_mwh=c.metrics.corrected_aep_mwh,
            n_turbines=c.suggested_count,
            rated_power_kw=rated,
            overrides=price,
        )
        places.append(
            {
                "rank": c.rank,
                "name": c.name,
                "lat": c.lat,
                "lon": c.lon,
                "depthM": c.depth_m,
                "coastKm": c.coast_km,
                "cyclones": c.cyclones,
                "turbine": c.turbine,
                "turbines": c.suggested_count,
                "yield": _yield_at(db, c.lat, c.lon, c.turbine_class_id, c.suggested_count),
                "monthMs": _month_ms().get((round(c.lat, 3), round(c.lon, 3))),
                "costBdt": round(c.metrics.installed_capacity_mw * q.capex_bdt_per_mw),
                "money": {
                    k: {
                        "bdtPerKwh": round(s.lcoe_bdt_per_mwh / 1000, 1),
                        "irrPct": None if s.irr is None else round(100 * s.irr, 1),
                    }
                    for k, s in (("physics", money.physics), ("ai", money.ml))
                },
            }
        )
    return {
        "searched": found.search.cells_searched,
        "suitable": found.search.cells_suitable,
        "excluded": found.search.excluded,
        "howRanked": found.search.how_ranked,
        "places": places,
        "disclaimer": found.disclaimer,
    }
