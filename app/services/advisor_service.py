"""LangGraph wind-farm advisor service (`POST /api/v1/advisor`).

Implements a fixed LangGraph workflow
(`START -> understand -> technical -> financial -> compare -> report`)
with at most 2 Groq LLM calls per request and deterministic Python nodes backed by existing
screening services (`site_service`, `resource_service`, `yield_service`, `ml_service`,
`financial_service`, `ranking_service`) and deterministic report building (`advisor_report`).
"""

import json
import logging
import threading
import time
import uuid
from functools import lru_cache
from typing import Any, TypedDict

import groq
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.memory import log_process_memory
from app.models.user import User
from app.reports import advisor_report
from app.schemas.advisor import (
    MAX_ADVISOR_SITES,
    AdvisorActionKind,
    AdvisorActionOut,
    AdvisorActionStatus,
    AdvisorIn,
    AdvisorInsightOut,
    AdvisorLanguage,
    AdvisorMLOut,
    AdvisorOut,
    AdvisorPhysicsOut,
    AdvisorRankingRowOut,
    AdvisorReportOut,
    AdvisorResourceOut,
    AdvisorSiteOut,
    AdvisorTechnicalOut,
    FinancialAssumptionsOverride,
)
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import (
    advisor_insight,
    chat_service,
    financial_service,
    ml_service,
    ranking_service,
    resource_service,
    site_service,
    yield_service,
)
from app.services.chat_service import ChatUnavailableError

logger = logging.getLogger(__name__)

MAX_LLM_CALLS = 2  # understand + report; deep analysis adds DEEP_EXTRA_LLM_CALLS
DEEP_EXTRA_LLM_CALLS = 2  # one financial commentary + one comparison commentary
UNDERSTAND_MAX_TOKENS = 256
ANSWER_MAX_TOKENS = 1600
SINGLE_SITE_NOTE = "single site, no comparison"

_VALID_INTENTS = frozenset({"single_site", "compare", "best_sites", "general"})
_TECHNICAL_SOURCES = (
    "app/data/reference_sites.json",
    "app/physics/aep.py",
    "app/data/ml_correction.json",
)

FIRST_CALL_MEMORY_LOCK = threading.Lock()
_first_advisor_memory_logged = False


def reset_first_call_memory_log() -> None:
    """Reset the first-call memory log guard (used in tests)."""
    global _first_advisor_memory_logged
    with FIRST_CALL_MEMORY_LOCK:
        _first_advisor_memory_logged = False


def _maybe_log_first_advisor_memory() -> None:
    global _first_advisor_memory_logged
    with FIRST_CALL_MEMORY_LOCK:
        if _first_advisor_memory_logged:
            return
        _first_advisor_memory_logged = True
    log_process_memory("first_advisor_call", log=logger)


class _AdvisorRuntime(TypedDict):
    db: Session
    owner: User
    client: groq.Groq


class AdvisorState(TypedDict):
    question: str
    requested_site_ids: list[str] | None
    requested_language: AdvisorLanguage | None
    requested_assumptions: dict[str, Any] | None
    deep_analysis: bool
    resolved_language: AdvisorLanguage
    intent: str
    selected_site_ids: list[str]
    sites: list[dict[str, Any]]
    ranking: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    sources: list[str]
    report: dict[str, Any]
    llm_calls: int
    answer: str
    financial_insight: dict[str, Any] | None
    comparison_insight: dict[str, Any] | None


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 2)


def _action_dict(
    name: str,
    kind: AdvisorActionKind,
    status: AdvisorActionStatus,
    summary: str,
    duration_ms: float,
) -> dict[str, Any]:
    return AdvisorActionOut(
        name=name,
        kind=kind,
        status=status,
        summary=summary,
        duration_ms=duration_ms,
    ).model_dump(mode="json")


def _append_sources(existing: list[str], additions: tuple[str, ...] | list[str]) -> list[str]:
    merged = list(existing)
    for src in additions:
        if src not in merged:
            merged.append(src)
    return merged


def _detect_language(question: str, requested: AdvisorLanguage | None) -> AdvisorLanguage:
    if requested in ("en", "bn"):
        return requested
    if any("\u0980" <= ch <= "\u09ff" for ch in question):
        return "bn"
    return "en"


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    for candidate in (cleaned,):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


def _complete_groq(
    client: groq.Groq,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
    temperature: float,
) -> tuple[str, str]:
    """Call Groq synchronously across configured models in fallback order (0 tool rounds)."""
    failed_models: set[str] = set()
    for model in chat_service.get_models():
        if model in failed_models:
            continue
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                stream=False,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        except Exception as exc:
            if chat_service.is_retryable_model_error(exc):
                failed_models.add(model)
                logger.warning(
                    "Groq advisor model skipped",
                    extra={
                        "model": model,
                        "status_code": getattr(exc, "status_code", None),
                        "error_type": type(exc).__name__,
                    },
                )
                continue
            if isinstance(exc, groq.APIStatusError):
                raise ChatUnavailableError(
                    f"Groq error {exc.status_code}: {exc.message}", status_code=502
                ) from exc
            raise

        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        content = getattr(message, "content", None) if message is not None else None
        if isinstance(content, str) and content.strip():
            return content.strip(), model
        failed_models.add(model)
        logger.warning("Groq model %s returned empty advisor content; trying next model.", model)

    raise ChatUnavailableError(chat_service.ALL_MODELS_FAILED_MESSAGE)


def _runtime_from_config(config: RunnableConfig) -> _AdvisorRuntime:
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        raise RuntimeError("Advisor graph missing runtime configuration.")
    return configurable  # type: ignore[return-value]


def _understand_node(state: AdvisorState, config: RunnableConfig) -> dict[str, Any]:
    rt = _runtime_from_config(config)
    db = rt["db"]
    owner = rt["owner"]
    client = rt["client"]

    actions = list(state["actions"])
    sources = list(state["sources"])
    llm_calls = state["llm_calls"]
    question = state["question"]
    requested_site_ids = state["requested_site_ids"]
    requested_language = state["requested_language"]

    if requested_site_ids:
        t0 = time.perf_counter()
        selected = requested_site_ids[:MAX_ADVISOR_SITES]
        resolved_lang = _detect_language(question, requested_language)
        intent = "compare" if len(selected) > 1 else "single_site"
        actions.append(
            _action_dict(
                "understand.select_sites",
                "llm",
                "skipped",
                f"Skipped LLM site selection; {len(selected)} site_id(s) supplied.",
                _elapsed_ms(t0),
            )
        )
        return {
            "resolved_language": resolved_lang,
            "intent": intent,
            "selected_site_ids": selected,
            "actions": actions,
            "sources": sources,
            "llm_calls": llm_calls,
        }

    t_list = time.perf_counter()
    try:
        owned_sites = site_service.list_sites(db, owner)
        actions.append(
            _action_dict(
                "understand.list_sites",
                "service",
                "completed",
                f"Loaded {len(owned_sites)} owned site(s).",
                _elapsed_ms(t_list),
            )
        )
    except Exception:
        owned_sites = []
        actions.append(
            _action_dict(
                "understand.list_sites",
                "service",
                "failed",
                "Failed to load owned sites.",
                _elapsed_ms(t_list),
            )
        )

    owned_by_id = {str(s.id): s for s in owned_sites}
    site_catalog = [{"site_id": str(s.id), "name": s.name} for s in owned_sites]

    if llm_calls >= MAX_LLM_CALLS:
        raise RuntimeError("Advisor LLM call limit exceeded before understand step.")

    t_llm = time.perf_counter()
    llm_calls += 1
    system_prompt = (
        "You extract site selection, language, and intent for AEOLUS (Bangladesh wind screening).\n"
        "Respond with a single JSON object only (no markdown prose) matching:\n"
        '{"site_ids": ["<uuid>"], "language": "en"|"bn", '
        '"intent": "single_site"|"compare"|"best_sites"|"general"}\n'
        "Rules:\n"
        "- Select ONLY site_id values present in the provided owned_sites list (at most 5).\n"
        '- Use intent="best_sites" and site_ids=[] when the user asks which sites are best '
        "without naming specific sites.\n"
        '- Use language="bn" if the question is in Bangla (or requests Bangla), else "en".'
    )
    user_prompt = json.dumps(
        {"question": question, "owned_sites": site_catalog},
        ensure_ascii=False,
    )
    raw_text, model_used = _complete_groq(
        client,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=UNDERSTAND_MAX_TOKENS,
        temperature=0.0,
    )
    parsed = _extract_json_object(raw_text)

    selected = []
    intent = "general"
    llm_language: AdvisorLanguage | None = None

    if parsed is None:
        actions.append(
            _action_dict(
                "understand.select_sites",
                "llm",
                "failed",
                f"Failed to parse structured site selection from {model_used}.",
                _elapsed_ms(t_llm),
            )
        )
    else:
        raw_ids = parsed.get("site_ids")
        if isinstance(raw_ids, list):
            for item in raw_ids:
                sid = str(item)
                if sid in owned_by_id and sid not in selected:
                    selected.append(sid)
                    if len(selected) >= MAX_ADVISOR_SITES:
                        break
        raw_intent = parsed.get("intent")
        if isinstance(raw_intent, str) and raw_intent in _VALID_INTENTS:
            intent = raw_intent
        raw_lang = parsed.get("language")
        if raw_lang in ("en", "bn"):
            llm_language = raw_lang
        actions.append(
            _action_dict(
                "understand.select_sites",
                "llm",
                "completed",
                f"Selected {len(selected)} site(s) with intent '{intent}' via {model_used}.",
                _elapsed_ms(t_llm),
            )
        )

    resolved_lang: AdvisorLanguage = (
        requested_language
        if requested_language in ("en", "bn")
        else (llm_language if llm_language is not None else _detect_language(question, None))
    )

    if not selected and intent == "best_sites" and owned_sites:
        t_rank = time.perf_counter()
        try:
            bd_rank = ranking_service.rank_bangladesh_sites(db)
            owned_by_name = {s.name.casefold(): str(s.id) for s in owned_sites}
            for ref in bd_rank.sites:
                matched_id = owned_by_name.get(ref.name.casefold())
                if matched_id and matched_id not in selected:
                    selected.append(matched_id)
                    if len(selected) >= MAX_ADVISOR_SITES:
                        break
            sources = _append_sources(sources, ("app/data/reference_sites.json",))
            actions.append(
                _action_dict(
                    "understand.rank_bangladesh_sites",
                    "service",
                    "completed",
                    f"Ranked Bangladesh reference sites; matched {len(selected)} owned site(s).",
                    _elapsed_ms(t_rank),
                )
            )
        except Exception:
            actions.append(
                _action_dict(
                    "understand.rank_bangladesh_sites",
                    "service",
                    "failed",
                    "Failed to rank Bangladesh reference sites.",
                    _elapsed_ms(t_rank),
                )
            )

    return {
        "resolved_language": resolved_lang,
        "intent": intent,
        "selected_site_ids": selected,
        "actions": actions,
        "sources": sources,
        "llm_calls": llm_calls,
    }


def _technical_node(state: AdvisorState, config: RunnableConfig) -> dict[str, Any]:
    rt = _runtime_from_config(config)
    db = rt["db"]
    owner = rt["owner"]

    actions = list(state["actions"])
    sources = list(state["sources"])
    selected_site_ids = state["selected_site_ids"]

    if not selected_site_ids:
        actions.append(
            _action_dict(
                "technical.evaluate_sites",
                "node",
                "skipped",
                "No target sites selected for technical evaluation.",
                0.0,
            )
        )
        return {"sites": [], "actions": actions, "sources": sources}

    evaluated_sites: list[dict[str, Any]] = []
    for sid_str in selected_site_ids[:MAX_ADVISOR_SITES]:
        t_site = time.perf_counter()
        try:
            site_uuid = uuid.UUID(sid_str)
            site = site_service.get_site(db, owner, site_uuid)
            actions.append(
                _action_dict(
                    "technical.get_site",
                    "service",
                    "completed",
                    f"Loaded site '{site.name}'.",
                    _elapsed_ms(t_site),
                )
            )
        except (AppError, ValueError):
            actions.append(
                _action_dict(
                    "technical.get_site",
                    "service",
                    "failed",
                    f"Site '{sid_str}' was not found or is not accessible.",
                    _elapsed_ms(t_site),
                )
            )
            continue
        except Exception:
            actions.append(
                _action_dict(
                    "technical.get_site",
                    "service",
                    "failed",
                    f"Failed to load site '{sid_str}'.",
                    _elapsed_ms(t_site),
                )
            )
            continue

        site_ok = True

        t_res = time.perf_counter()
        resource = None
        try:
            lat, lon = site_service.point_lat_lon(site.center)
            resource = resource_service.get_resource_for_coords(lat, lon, site_id=site.id)
            actions.append(
                _action_dict(
                    "technical.resource",
                    "service",
                    "completed",
                    f"Matched nearest reference '{resource.matched_reference.name}' "
                    f"(mean {resource.mean_ws_ms} m/s).",
                    _elapsed_ms(t_res),
                )
            )
        except Exception:
            site_ok = False
            actions.append(
                _action_dict(
                    "technical.resource",
                    "service",
                    "failed",
                    f"Failed to resolve wind resource for '{site.name}'.",
                    _elapsed_ms(t_res),
                )
            )

        t_phys = time.perf_counter()
        phys = None
        try:
            phys = yield_service.compute_site_yield(db, site)
            actions.append(
                _action_dict(
                    "technical.physics_yield",
                    "service",
                    "completed",
                    f"Computed physics yield for '{site.name}' ({phys.physics_aep_mwh} MWh/yr).",
                    _elapsed_ms(t_phys),
                )
            )
        except Exception:
            site_ok = False
            actions.append(
                _action_dict(
                    "technical.physics_yield",
                    "service",
                    "failed",
                    f"Failed to compute physics yield for '{site.name}'.",
                    _elapsed_ms(t_phys),
                )
            )

        t_ml = time.perf_counter()
        ml = None
        try:
            ml = ml_service.compute_site_yield_ml(db, site)
            actions.append(
                _action_dict(
                    "technical.ml_yield",
                    "service",
                    "completed",
                    f"Computed ML upper-range yield for '{site.name}' "
                    f"({ml.corrected_aep_mwh} MWh/yr, extrapolating={ml.extrapolating}).",
                    _elapsed_ms(t_ml),
                )
            )
        except Exception:
            site_ok = False
            actions.append(
                _action_dict(
                    "technical.ml_yield",
                    "service",
                    "failed",
                    f"Failed to compute ML yield for '{site.name}'.",
                    _elapsed_ms(t_ml),
                )
            )

        if site_ok and resource is not None and phys is not None and ml is not None:
            site_out = AdvisorSiteOut(
                site_id=site.id,
                name=site.name,
                extrapolating=ml.extrapolating,
                technical=AdvisorTechnicalOut(
                    resource=AdvisorResourceOut(
                        mean_ws_ms=resource.mean_ws_ms,
                        weibull_k=resource.weibull_k,
                        weibull_a=resource.weibull_a,
                        dominant_dir_deg=resource.dominant_dir_deg,
                        air_density=resource.air_density,
                        matched_reference=resource.matched_reference,
                    ),
                    physics=AdvisorPhysicsOut(
                        aep_mwh=phys.physics_aep_mwh,
                        capacity_factor=phys.physics_cf,
                        turbine_class_id=phys.turbine_class_id,
                        n_turbines=phys.n_turbines,
                        rated_power_kw=phys.rated_power_kw,
                    ),
                    ml=AdvisorMLOut(
                        aep_mwh=ml.corrected_aep_mwh,
                        capacity_factor=ml.corrected_cf,
                        correction_factor=ml.factor,
                        range_cf=ml.range_cf,
                        caveat=ml.caveat,
                    ),
                ),
            )
            evaluated_sites.append(site_out.model_dump(mode="json"))
            sources = _append_sources(sources, _TECHNICAL_SOURCES)

    return {"sites": evaluated_sites, "actions": actions, "sources": sources}


def _deep_insight(
    state: AdvisorState, config: RunnableConfig, kind: str, facts: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One guarded LLM commentary (deep analysis). Returns (insight dict, action dict)."""
    t0 = time.perf_counter()
    client = _runtime_from_config(config)["client"]
    insight = advisor_insight.build_insight(
        kind=kind,
        facts=facts,
        complete=lambda messages: _complete_groq(
            client, messages, max_tokens=advisor_insight.INSIGHT_MAX_TOKENS, temperature=0.2
        ),
    )
    status = "completed" if insight.status == "ok" else "failed"
    detail = (
        f"via {insight.model_used}" if insight.status == "ok" else f"failed: {insight.error_code}"
    )
    action = _action_dict(
        f"{kind}.llm_commentary",
        "llm",
        status,
        f"Deep-analysis {kind} commentary {detail}.",
        _elapsed_ms(t0),
    )
    return insight.model_dump(mode="json"), action


def _financial_node(state: AdvisorState, config: RunnableConfig) -> dict[str, Any]:
    actions = list(state["actions"])
    sources = list(state["sources"])
    sites = state["sites"]

    if not sites:
        actions.append(
            _action_dict(
                "financial.evaluate_sites",
                "node",
                "skipped",
                "No evaluated sites for financial calculation.",
                0.0,
            )
        )
        return {"actions": actions}

    raw_overrides = state["requested_assumptions"]
    overrides = (
        FinancialAssumptionsOverride.model_validate(raw_overrides)
        if raw_overrides is not None
        else None
    )

    updated_sites: list[dict[str, Any]] = []
    for site_item in sites:
        t0 = time.perf_counter()
        site_copy = dict(site_item)
        site_name = str(site_copy.get("name", site_copy.get("site_id", "unknown")))
        try:
            tech = site_copy["technical"]
            phys = tech["physics"]
            ml = tech["ml"]
            fin = financial_service.evaluate_site_financials(
                physics_aep_mwh=float(phys["aep_mwh"]),
                ml_aep_mwh=float(ml["aep_mwh"]),
                n_turbines=int(phys["n_turbines"]),
                rated_power_kw=float(phys["rated_power_kw"]),
                overrides=overrides,
            )
            site_copy["financial"] = fin.model_dump(mode="json")
            phys_lcoe = (
                f"{fin.physics.lcoe_bdt_per_mwh:.2f} BDT/MWh"
                if fin.physics.lcoe_bdt_per_mwh is not None
                else "N/A (0 AEP)"
            )
            ml_lcoe = (
                f"{fin.ml.lcoe_bdt_per_mwh:.2f} BDT/MWh"
                if fin.ml.lcoe_bdt_per_mwh is not None
                else "N/A (0 AEP)"
            )
            actions.append(
                _action_dict(
                    "financial.evaluate_site",
                    "service",
                    "completed",
                    f"Computed BDT LCOE/NPV for '{site_name}' "
                    f"(physics LCOE {phys_lcoe}; ML LCOE {ml_lcoe}).",
                    _elapsed_ms(t0),
                )
            )
            sources = _append_sources(sources, (financial_service.FINANCIAL_SOURCE,))
        except Exception:
            site_copy["financial"] = None
            actions.append(
                _action_dict(
                    "financial.evaluate_site",
                    "service",
                    "failed",
                    f"Failed to compute financial screening metrics for '{site_name}'.",
                    _elapsed_ms(t0),
                )
            )
        updated_sites.append(site_copy)

    update: dict[str, Any] = {"sites": updated_sites, "actions": actions, "sources": sources}
    if state["deep_analysis"]:
        facts = [
            advisor_insight.financial_facts(s, overrides)
            for s in updated_sites
            if s.get("financial") is not None
        ]
        if facts:
            insight, action = _deep_insight(state, config, "financial", facts)
            update["financial_insight"] = insight
            update["actions"] = [*actions, action]
            update["llm_calls"] = state["llm_calls"] + 1
    return update


def _rank_sites(state: AdvisorState) -> dict[str, Any]:
    t0 = time.perf_counter()
    actions = list(state["actions"])
    sites = state["sites"]

    if not sites:
        actions.append(
            _action_dict(
                "compare.rank_sites",
                "node",
                "skipped",
                "No evaluated sites to compare.",
                0.0,
            )
        )
        return {"ranking": [], "actions": actions}

    total = len(sites)
    if total == 1:
        s = sites[0]
        tech = s["technical"]
        row = AdvisorRankingRowOut(
            rank=1,
            total=1,
            site_id=uuid.UUID(str(s["site_id"])),
            name=s["name"],
            sort_metric="physics_cf",
            physics_aep_mwh=tech["physics"]["aep_mwh"],
            physics_cf=tech["physics"]["capacity_factor"],
            ml_aep_mwh=tech["ml"]["aep_mwh"],
            ml_cf=tech["ml"]["capacity_factor"],
            ml_correction_factor=tech["ml"]["correction_factor"],
            extrapolating=bool(s["extrapolating"]),
            note=SINGLE_SITE_NOTE,
        )
        actions.append(
            _action_dict(
                "compare.rank_sites",
                "node",
                "completed",
                f"Single site '{s['name']}' evaluated (rank 1 of 1; {SINGLE_SITE_NOTE}).",
                _elapsed_ms(t0),
            )
        )
        return {"ranking": [row.model_dump(mode="json")], "actions": actions}

    ordered = sorted(
        sites,
        key=lambda item: (
            -item["technical"]["physics"]["capacity_factor"],
            -item["technical"]["resource"]["mean_ws_ms"],
            item["name"].lower(),
            str(item["site_id"]),
        ),
    )
    ranking_rows = [
        AdvisorRankingRowOut(
            rank=idx,
            total=total,
            site_id=uuid.UUID(str(s["site_id"])),
            name=s["name"],
            sort_metric="physics_cf",
            physics_aep_mwh=s["technical"]["physics"]["aep_mwh"],
            physics_cf=s["technical"]["physics"]["capacity_factor"],
            ml_aep_mwh=s["technical"]["ml"]["aep_mwh"],
            ml_cf=s["technical"]["ml"]["capacity_factor"],
            ml_correction_factor=s["technical"]["ml"]["correction_factor"],
            extrapolating=bool(s["extrapolating"]),
            note=None,
        ).model_dump(mode="json")
        for idx, s in enumerate(ordered, start=1)
    ]
    top_name = ordered[0]["name"]
    actions.append(
        _action_dict(
            "compare.rank_sites",
            "node",
            "completed",
            f"Ranked {total} sites by physics_cf descending (top: '{top_name}').",
            _elapsed_ms(t0),
        )
    )
    return {"ranking": ranking_rows, "actions": actions}


def _compare_node(state: AdvisorState, config: RunnableConfig) -> dict[str, Any]:
    update = _rank_sites(state)
    if state["deep_analysis"] and state["sites"]:
        facts = [advisor_insight.comparison_facts(s) for s in state["sites"]]
        insight, action = _deep_insight(state, config, "comparison", facts)
        update["comparison_insight"] = insight
        update["actions"] = [*update["actions"], action]
        update["llm_calls"] = state["llm_calls"] + 1
    return update


def _report_node(state: AdvisorState, config: RunnableConfig) -> dict[str, Any]:
    rt = _runtime_from_config(config)
    client = rt["client"]

    actions = list(state["actions"])
    llm_calls = state["llm_calls"]
    language = state["resolved_language"]

    t_build = time.perf_counter()
    report_out = advisor_report.build_advisor_report(
        language=language,
        sites=state["sites"],
        ranking=state["ranking"],
        actions=actions,
        sources=state["sources"],
    )
    actions.append(
        _action_dict(
            "report.build_sections",
            "node",
            "completed",
            f"Built {len(report_out.sections)} structured report section(s).",
            _elapsed_ms(t_build),
        )
    )

    limit = MAX_LLM_CALLS + (DEEP_EXTRA_LLM_CALLS if state["deep_analysis"] else 0)
    if llm_calls >= limit:
        raise RuntimeError("Advisor LLM call limit exceeded before report step.")

    t_llm = time.perf_counter()
    llm_calls += 1
    messages = advisor_report.build_narrative_messages(
        question=state["question"],
        intent=state["intent"],
        language=language,
        report=report_out,
    )

    answer_text, model_used = _complete_groq(
        client,
        messages,
        max_tokens=ANSWER_MAX_TOKENS,
        temperature=0.2,
    )
    actions.append(
        _action_dict(
            "report.generate_narrative",
            "llm",
            "completed",
            f"Generated {language} report narrative via {model_used}.",
            _elapsed_ms(t_llm),
        )
    )
    return {
        "report": report_out.model_dump(mode="json"),
        "answer": answer_text,
        "actions": actions,
        "llm_calls": llm_calls,
    }


@lru_cache(maxsize=1)
def _compiled_advisor_graph() -> Any:
    builder = StateGraph(AdvisorState)
    builder.add_node("understand", _understand_node)
    builder.add_node("technical", _technical_node)
    builder.add_node("financial", _financial_node)
    builder.add_node("compare", _compare_node)
    builder.add_node("report", _report_node)

    builder.add_edge(START, "understand")
    builder.add_edge("understand", "technical")
    builder.add_edge("technical", "financial")
    builder.add_edge("financial", "compare")
    builder.add_edge("compare", "report")
    builder.add_edge("report", END)
    return builder.compile()


def _insight_or_none(raw: dict[str, Any] | None) -> AdvisorInsightOut | None:
    return None if raw is None else AdvisorInsightOut.model_validate(raw)


def run_advisor(
    db: Session,
    owner: User,
    body: AdvisorIn,
    *,
    client: groq.Groq | None = None,
) -> AdvisorOut:
    """Execute the LangGraph technical, financial, and reporting advisor workflow."""
    groq_client = client if client is not None else chat_service.get_client()

    initial_state: AdvisorState = {
        "question": body.question,
        "requested_site_ids": (
            [str(sid) for sid in body.site_ids] if body.site_ids is not None else None
        ),
        "requested_language": body.language,
        "requested_assumptions": (
            body.assumptions.model_dump(exclude_none=True) if body.assumptions is not None else None
        ),
        "resolved_language": _detect_language(body.question, body.language),
        "intent": "general",
        "selected_site_ids": [],
        "sites": [],
        "ranking": [],
        "actions": [],
        "sources": [],
        "report": {},
        "llm_calls": 0,
        "answer": "",
        "deep_analysis": body.deep_analysis,
        "financial_insight": None,
        "comparison_insight": None,
    }

    graph = _compiled_advisor_graph()
    final_state: AdvisorState = graph.invoke(
        initial_state,
        config={"configurable": {"db": db, "owner": owner, "client": groq_client}},
    )

    logger.info(
        "advisor completed",
        extra={
            "language": final_state["resolved_language"],
            "site_count": len(final_state["sites"]),
            "llm_calls": final_state["llm_calls"],
        },
    )
    _maybe_log_first_advisor_memory()

    return AdvisorOut(
        answer=final_state["answer"],
        language=final_state["resolved_language"],
        sites=[AdvisorSiteOut.model_validate(s) for s in final_state["sites"]],
        ranking=[AdvisorRankingRowOut.model_validate(r) for r in final_state["ranking"]],
        report=AdvisorReportOut.model_validate(final_state["report"]),
        actions=[AdvisorActionOut.model_validate(a) for a in final_state["actions"]],
        sources=final_state["sources"],
        financial_insight=_insight_or_none(final_state["financial_insight"]),
        comparison_insight=_insight_or_none(final_state["comparison_insight"]),
        disclaimer=DEMO_DISCLAIMER,
    )
