"""Deep-analysis facts and guarded LLM commentary for the advisor's financial and compare steps.

Everything numeric is computed here in code: a financial sensitivity grid (capex, tariff,
discount rate, a combined downside and upside, break-even tariff) and a benchmark of each site
against the Bangladesh reference sites and the labelled international (US EIA-923) reference
sites. The LLM only writes commentary over those facts. Its text is then checked: it must carry
the disclaimer and may not state a number that is not in the facts. A failed check is reported as
an explicit `status: "failed"` insight with an error code, never replaced by made-up text.

The platform has no live market feed. The prompt says so, and forbids tariffs, prices, policy
dates or interest rates that are not in the facts; general world context may only be described
qualitatively and must be labelled as not coming from platform data.
"""

from __future__ import annotations

import json
from typing import Any

from app.agents.common import unsupported_numbers
from app.core.wording import NAMING_RULE
from app.schemas.advisor import (
    AdvisorInsightOut,
    FinancialAssumptionsOverride,
)
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import financial_service, resource_service

PEERS_PER_GROUP = 3
INSIGHT_MAX_TOKENS = 1200
INSIGHT_ATTEMPTS = 2  # first answer + one corrective retry

COMMON_PROMPT = (
    "You are a wind-energy screening analyst for AEOLUS. You receive FACTS as JSON, all computed "
    "by the platform.\n"
    "Rules (no exceptions):\n"
    "- Quote every number exactly as it appears in FACTS, including its minus sign. Do not round "
    "differently, convert units, or add any number that is not in FACTS (no prices, tariffs, "
    "interest rates, dates or statistics from memory). Do not write dataset codes or other "
    "labels that contain digits.\n"
    "- The platform has NO live market data. Say so once. You may describe general world "
    "drivers (financing conditions, equipment costs, grid and policy risk) only in words, "
    "labelled 'general context, not platform data', with no numbers.\n"
    "- Physics is the conservative baseline; AI is an upper-range scenario. Never call either "
    "a prediction, a guarantee or bankable.\n"
    "- Be concise: short paragraphs or a short list, at most 350 words.\n"
    f"{NAMING_RULE}"
    f"- End with this sentence exactly: {DEMO_DISCLAIMER}\n"
)
FINANCIAL_PROMPT = (
    COMMON_PROMPT
    + "Task: explain the financial sensitivity of each site. Say which inputs move NPV/IRR most, "
    "where NPV turns negative, what the break-even tariff means compared with the base tariff, "
    "and which combined case (downside/upside) matters. All costs are BDT, illustrative "
    "assumptions."
)
COMPARE_PROMPT = (
    COMMON_PROMPT
    + "Task: compare each site with the Bangladesh reference sites and the international "
    "labelled sites in FACTS. State where it sits (percentile), name the nearest peers, and "
    "note that international peers are US wind farms with measured capacity factors, so the "
    "comparison is of resource and screening yield, not of economics or policy."
)


# ------------------------------------------------------------------ financial facts


def _override(base, **changes) -> FinancialAssumptionsOverride:
    data = {
        "capex_bdt_per_mw": base.capex_bdt_per_mw,
        "fixed_opex_bdt_per_mw_year": base.fixed_opex_bdt_per_mw_year,
        "variable_opex_bdt_per_mwh": base.variable_opex_bdt_per_mwh,
        "tariff_bdt_per_mwh": base.tariff_bdt_per_mwh,
        "discount_rate": base.discount_rate,
        "project_life_years": base.project_life_years,
        "degradation_per_year": base.degradation_per_year,
    }
    data.update(changes)
    return FinancialAssumptionsOverride(**data)


def _pct(irr: float | None) -> float | None:
    return None if irr is None else round(irr * 100.0, 1)


def _row(name: str, fin) -> dict[str, Any]:
    return {
        "case": name,
        "physics_lcoe_bdt_per_mwh": fin.physics.lcoe_bdt_per_mwh,
        "physics_npv_bdt": fin.physics.npv_bdt,
        "physics_irr_pct": _pct(fin.physics.irr),
        "ml_lcoe_bdt_per_mwh": fin.ml.lcoe_bdt_per_mwh,
        "ml_npv_bdt": fin.ml.npv_bdt,
        "ml_irr_pct": _pct(fin.ml.irr),
    }


def financial_facts(site: dict[str, Any], overrides: FinancialAssumptionsOverride | None):
    """Sensitivity grid for one site. Pure computation, no LLM."""
    tech = site["technical"]
    phys, ml = tech["physics"], tech["ml"]
    base = financial_service.resolve_assumptions(overrides)

    def run(**changes):
        return financial_service.evaluate_site_financials(
            physics_aep_mwh=float(phys["aep_mwh"]),
            ml_aep_mwh=float(ml["aep_mwh"]),
            n_turbines=int(phys["n_turbines"]),
            rated_power_kw=float(phys["rated_power_kw"]),
            overrides=_override(base, **changes),
        )

    cap, tar, rate = base.capex_bdt_per_mw, base.tariff_bdt_per_mwh, base.discount_rate
    cases = {
        "base": {},
        "capex -20%": {"capex_bdt_per_mw": round(cap * 0.8, 2)},
        "capex +20%": {"capex_bdt_per_mw": round(cap * 1.2, 2)},
        "tariff -20%": {"tariff_bdt_per_mwh": round(tar * 0.8, 2)},
        "tariff +20%": {"tariff_bdt_per_mwh": round(tar * 1.2, 2)},
        "discount rate -4 points": {"discount_rate": round(max(0.0, rate - 0.04), 4)},
        "discount rate +4 points": {"discount_rate": round(min(1.0, rate + 0.04), 4)},
        "combined downside (capex +20%, tariff -20%)": {
            "capex_bdt_per_mw": round(cap * 1.2, 2),
            "tariff_bdt_per_mwh": round(tar * 0.8, 2),
        },
        "combined upside (capex -20%, tariff +20%)": {
            "capex_bdt_per_mw": round(cap * 0.8, 2),
            "tariff_bdt_per_mwh": round(tar * 1.2, 2),
        },
    }
    rows = [_row(name, run(**ch)) for name, ch in cases.items()]

    # NPV is linear in the tariff, so the break-even tariff is exact from two evaluations.
    breakeven: dict[str, float | None] = {}
    lo, hi = run(tariff_bdt_per_mwh=0.0), run()
    for label, a, b in (("physics", lo.physics, hi.physics), ("ml", lo.ml, hi.ml)):
        slope = (b.npv_bdt - a.npv_bdt) / tar if tar else 0.0
        breakeven[f"{label}_breakeven_tariff_bdt_per_mwh"] = (
            round(-a.npv_bdt / slope, 1) if slope > 0 else None
        )
    return {
        "site": site["name"],
        "capacity_mw": hi.capacity_mw,
        "assumptions": base.model_dump(mode="json"),
        "assumption_label": financial_service.ASSUMPTION_LABEL,
        "currency": "BDT",
        "base_tariff_bdt_per_mwh": tar,
        "cases": rows,
        **breakeven,
    }


# ------------------------------------------------------------------ comparison facts


def _percentile(value: float, group: list[float]) -> float | None:
    if not group:
        return None
    return round(100.0 * sum(1 for g in group if g <= value) / len(group), 1)


def comparison_facts(site: dict[str, Any]) -> dict[str, Any]:
    """Benchmark one site against the Bangladesh and the international reference sites."""
    tech = site["technical"]
    ws = float(tech["resource"]["mean_ws_ms"])
    cf = float(tech["physics"]["capacity_factor"])
    refs = resource_service.load_reference_sites()
    groups = {
        "bangladesh": [r for r in refs if r.state == "BD"],
        "international_us_eia923": [r for r in refs if r.state != "BD"],
    }
    out: dict[str, Any] = {
        "site": site["name"],
        "mean_wind_speed_ms": round(ws, 2),
        "physics_capacity_factor": round(cf, 4),
        "ml_capacity_factor_upper": round(float(tech["ml"]["capacity_factor"]), 4),
        "extrapolating": bool(site["extrapolating"]),
    }
    for label, group in groups.items():
        nearest = sorted(group, key=lambda r: abs(r.mean_ws_ms - ws))[:PEERS_PER_GROUP]
        out[label] = {
            "count": len(group),
            "wind_speed_percentile": _percentile(ws, [r.mean_ws_ms for r in group]),
            "physics_cf_percentile": _percentile(cf, [r.physics_cf for r in group]),
            "group_mean_wind_speed_ms": round(sum(r.mean_ws_ms for r in group) / len(group), 2),
            "nearest_by_wind_speed": [
                {
                    "name": r.name,
                    "state": r.state,
                    "mean_wind_speed_ms": round(r.mean_ws_ms, 2),
                    "physics_capacity_factor": round(r.physics_cf, 4),
                    "measured_capacity_factor": (
                        None if r.actual_cf is None else round(float(r.actual_cf), 4)
                    ),
                }
                for r in nearest
            ],
        }
    return out


# ------------------------------------------------------------------ guarded commentary


def _check(text: str, facts: list[dict[str, Any]]) -> list[str]:
    problems = []
    if "not bankable" not in text.lower():
        problems.append("the disclaimer sentence is missing")
    bad = unsupported_numbers(text, [facts])
    if bad:
        problems.append(f"it states numbers that are not in the facts: {bad[:5]}")
    return problems


def build_insight(
    *,
    kind: str,
    facts: list[dict[str, Any]],
    complete,
) -> AdvisorInsightOut:
    """Ask the LLM for commentary over `facts` and verify it; `complete` returns (text, model)."""
    prompt = FINANCIAL_PROMPT if kind == "financial" else COMPARE_PROMPT
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps({"FACTS": facts}, ensure_ascii=False)},
    ]
    model = None
    for attempt in range(INSIGHT_ATTEMPTS):
        try:
            text, model = complete(messages)
        except Exception as exc:  # noqa: BLE001 - reported as a typed failure, not swallowed
            return AdvisorInsightOut(
                kind=kind,
                status="failed",
                error_code=getattr(exc, "code", "INSIGHT_LLM_FAILED"),
                error_message=str(exc)[:300],
                facts=facts,
                model_used=model,
            )
        problems = _check(text, facts)
        if not problems:
            break
        if attempt + 1 < INSIGHT_ATTEMPTS:
            # One corrective retry: the same guard checks the rewrite; nothing is patched in.
            messages = [
                *messages,
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": "Your commentary was rejected: "
                    + "; ".join(problems)
                    + ". Rewrite it. Copy every number exactly as written in FACTS (with its "
                    "sign), state no other number, and end with this sentence exactly: "
                    + DEMO_DISCLAIMER,
                },
            ]
    if problems:
        return AdvisorInsightOut(
            kind=kind,
            status="failed",
            error_code="AGENT_OUTPUT_INVALID",
            error_message="The commentary was rejected: " + "; ".join(problems) + ".",
            facts=facts,
            model_used=model,
        )
    return AdvisorInsightOut(
        kind=kind, status="ok", text=text.strip(), model_used=model, facts=facts
    )
