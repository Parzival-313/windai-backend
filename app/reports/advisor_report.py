"""Deterministic structured report builder and bilingual narrative prompt builder (PB3)."""

import json
from typing import Any

from app.core.wording import NAMING_RULE
from app.schemas.advisor import (
    ASSUMPTION_LABEL,
    ML_FINANCIAL_CAVEAT,
    AdvisorLanguage,
    AdvisorReportOut,
    AdvisorReportSectionOut,
)
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import financial_service, ml_service

_YIELD_COMPARISON_NOTE = (
    "Physics yield is the lower, conservative screening estimate; AI-corrected yield is an "
    "upper-range scenario learned from 30 US wind farms, not a prediction or bankable estimate."
)
_BASE_SCREENING_LIMITATION = (
    "Screening-level assessment only: no wake model, no site SCADA measurements, "
    "and no bankable exceedance-probability analysis."
)
_PHYSICS_ML_LIMITATION = (
    "Physics yield is the lower, conservative screening estimate; AI-corrected yield is an "
    "upper-range scenario learned from a small 30-site US demo dataset, not a prediction or "
    "bankable estimate."
)


def _build_site_overview_section(sites: list[dict[str, Any]]) -> AdvisorReportSectionOut | None:
    if not sites:
        return None
    rows: list[dict[str, Any]] = []
    for s in sites:
        phys = s.get("technical", {}).get("physics", {})
        fin = s.get("financial")
        n_turbines = int(phys["n_turbines"])
        rated_power_kw = float(phys["rated_power_kw"])
        capacity_mw = (
            fin["capacity_mw"]
            if isinstance(fin, dict) and "capacity_mw" in fin
            else financial_service.compute_capacity_mw(n_turbines, rated_power_kw)
        )
        rows.append(
            {
                "site_id": str(s["site_id"]),
                "name": s["name"],
                "turbine_class_id": phys["turbine_class_id"],
                "n_turbines": n_turbines,
                "rated_power_kw": rated_power_kw,
                "capacity_mw": capacity_mw,
                "extrapolating": bool(s.get("extrapolating", False)),
            }
        )
    return AdvisorReportSectionOut(
        key="site_overview",
        title="Site Overview",
        data={"site_count": len(rows), "sites": rows},
    )


def _build_wind_resource_section(sites: list[dict[str, Any]]) -> AdvisorReportSectionOut | None:
    rows: list[dict[str, Any]] = []
    for s in sites:
        res = s.get("technical", {}).get("resource")
        if not isinstance(res, dict):
            continue
        rows.append(
            {
                "site_id": str(s["site_id"]),
                "name": s["name"],
                "mean_ws_ms": res["mean_ws_ms"],
                "weibull_k": res["weibull_k"],
                "weibull_a": res["weibull_a"],
                "dominant_dir_deg": res["dominant_dir_deg"],
                "air_density": res["air_density"],
                "matched_reference": res["matched_reference"],
            }
        )
    if not rows:
        return None
    return AdvisorReportSectionOut(
        key="wind_resource",
        title="Wind Resource",
        data={"sites": rows},
    )


def _build_yield_comparison_section(
    sites: list[dict[str, Any]],
    ranking: list[dict[str, Any]],
) -> AdvisorReportSectionOut | None:
    rows: list[dict[str, Any]] = []
    for s in sites:
        tech = s.get("technical", {})
        phys = tech.get("physics")
        ml = tech.get("ml")
        if not isinstance(phys, dict) or not isinstance(ml, dict):
            continue
        rows.append(
            {
                "site_id": str(s["site_id"]),
                "name": s["name"],
                "extrapolating": bool(s.get("extrapolating", False)),
                "physics": phys,
                "ml": ml,
            }
        )
    if not rows:
        return None
    data: dict[str, Any] = {"sites": rows, "note": _YIELD_COMPARISON_NOTE}
    if ranking:
        data["ranking"] = list(ranking)
    return AdvisorReportSectionOut(
        key="yield_comparison",
        title="Physics vs AI Yield",
        data=data,
    )


def _build_financial_section(sites: list[dict[str, Any]]) -> AdvisorReportSectionOut | None:
    fin_rows: list[dict[str, Any]] = []
    first_assumptions: dict[str, Any] | None = None
    for s in sites:
        fin = s.get("financial")
        if not isinstance(fin, dict):
            continue
        if first_assumptions is None:
            first_assumptions = fin["assumptions"]
        fin_rows.append(
            {
                "site_id": str(s["site_id"]),
                "name": s["name"],
                "extrapolating": bool(s.get("extrapolating", False)),
                "capacity_mw": fin["capacity_mw"],
                "physics": fin["physics"],
                "ml": fin["ml"],
            }
        )
    if not fin_rows:
        return None
    return AdvisorReportSectionOut(
        key="financial",
        title="Financial Screening Results (BDT)",
        data={
            "currency": "BDT",
            "assumption_label": ASSUMPTION_LABEL,
            "ml_caveat": ML_FINANCIAL_CAVEAT,
            "assumptions": first_assumptions,
            "sites": fin_rows,
        },
    )


def _build_limitations_section(
    sites: list[dict[str, Any]],
    actions: list[dict[str, Any]],
) -> AdvisorReportSectionOut:
    items: list[str] = [_BASE_SCREENING_LIMITATION]
    extrapolating_sites: list[str] = []

    if sites:
        items.append(_PHYSICS_ML_LIMITATION)
        artifact = ml_service.load_ml_correction()
        for s in sites:
            if s.get("extrapolating") is True:
                extrapolating_sites.append(s["name"])
                mean_ws = s["technical"]["resource"]["mean_ws_ms"]
                items.append(
                    f"Extrapolating ({s['name']}): site mean wind speed ({mean_ws} m/s) "
                    f"is outside the US training wind-speed range "
                    f"({artifact.training_ws_min_ms}\u2013{artifact.training_ws_max_ms} m/s); "
                    "treat the AI-corrected upper scenario with extra caution."
                )
            if s["technical"]["physics"]["n_turbines"] == 0:
                items.append(
                    f"Zero turbines placed ({s['name']}): n_turbines=0, "
                    "so site AEP is 0.0 MWh and LCOE is undefined."
                )
    else:
        items.append("No site technical or financial data was evaluated for this request.")

    if any(isinstance(s.get("financial"), dict) for s in sites):
        items.append(
            f"Financial outputs (BDT LCOE, NPV and IRR only) rely on placeholder assumptions "
            f"labelled '{ASSUMPTION_LABEL}', not Bangladesh market data."
        )

    failed_actions: list[dict[str, str]] = []
    for action in actions:
        if action.get("status") == "failed":
            name = str(action.get("name", "unknown"))
            summary = str(action.get("summary", "step failed"))
            failed_actions.append({"name": name, "summary": summary})
            items.append(f"Failed step ({name}): {summary}")

    data: dict[str, Any] = {"items": items}
    if extrapolating_sites:
        data["extrapolating_sites"] = extrapolating_sites
    if failed_actions:
        data["failed_actions"] = failed_actions

    return AdvisorReportSectionOut(
        key="limitations",
        title="Limitations",
        data=data,
    )


def build_advisor_report(
    *,
    language: AdvisorLanguage,
    sites: list[dict[str, Any]],
    ranking: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    sources: list[str],
    forecast: list[dict[str, Any]] | None = None,
) -> AdvisorReportOut:
    """Build deterministic structured report sections strictly from real evaluated data."""
    sections: list[AdvisorReportSectionOut] = []

    for maybe_section in (
        _build_site_overview_section(sites),
        _build_wind_resource_section(sites),
        _build_yield_comparison_section(sites, ranking),
        _build_financial_section(sites),
    ):
        if maybe_section is not None:
            sections.append(maybe_section)

    if forecast:
        sections.append(
            AdvisorReportSectionOut(
                key="forecast",
                title="Wind Forecast",
                data={"sites": list(forecast)},
            )
        )

    if sources:
        sections.append(
            AdvisorReportSectionOut(
                key="data_sources",
                title="Data Sources",
                data={"sources": list(sources)},
            )
        )

    sections.append(_build_limitations_section(sites, actions))
    sections.append(
        AdvisorReportSectionOut(
            key="disclaimer",
            title="Disclaimer",
            data={"text": DEMO_DISCLAIMER},
        )
    )

    return AdvisorReportOut(
        language=language,
        sections=sections,
        disclaimer=DEMO_DISCLAIMER,
    )


def build_narrative_messages(
    *,
    question: str,
    intent: str,
    language: AdvisorLanguage,
    report: AdvisorReportOut,
) -> list[dict[str, str]]:
    """Build Groq messages instructing the LLM to explain only `report.sections`."""
    language_instruction = (
        "Write the response in clear, concise, professional English."
        if language == "en"
        else (
            "Write the response in clear, natural, professional Bangla "
            "(বাংলা, Bengali script). "
            "Keep all supplied numbers and engineering/currency units "
            "(m/s, MWh, MW, kW, kg/m³, %, BDT, BDT/MWh) exact, "
            "and convey every screening caveat and the non-bankable disclaimer in Bangla."
        )
    )
    system_prompt = (
        "You are the technical and financial wind-farm screening advisor for AEOLUS (Bangladesh).\n"
        "Strict rules:\n"
        "- Write the narrative strictly from the structured `report.sections` supplied in the "
        "JSON payload below. Never invent, estimate, convert, or cite external numbers, "
        "unprovided exceedance probabilities or DSCR; quote IRR only when the supplied "
        "`financial` section contains it.\n"
        "- When yield or financial sections exist, always present physics figures (lower, "
        "conservative screening estimate) and AI-corrected figures (upper-range scenario learned "
        "from 30 US farms, not a prediction or bankable forecast) side by side.\n"
        "- When the `financial` section is present, explicitly state that financial metrics are "
        f'built on "{ASSUMPTION_LABEL}" and clearly note the currency (BDT).\n'
        "- Whenever any site has `extrapolating: true` or appears in `limitations`, explicitly "
        "warn that its wind speed is outside the US training range (extrapolating).\n"
        "- If `limitations` includes failed steps or reports no evaluated sites, state clearly "
        "what failed or was unavailable and never fill gaps with guessed numbers.\n"
        f'- Always include the disclaimer "{DEMO_DISCLAIMER}".\n'
        "- Keep the narrative concise and complete so all supplied sections, caveats, "
        "and the disclaimer fit cleanly.\n"
        f"{NAMING_RULE}"
        f"- {language_instruction}"
    )
    payload = {
        "question": question,
        "language": language,
        "intent": intent,
        "report": report.model_dump(mode="json"),
    }
    user_prompt = (
        "Write the advisor narrative strictly from these structured report sections:\n"
        f"{json.dumps(payload, indent=2, ensure_ascii=False)}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
