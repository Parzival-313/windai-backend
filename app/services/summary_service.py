"""Site AI executive screening summary service (`POST /api/v1/sites/{id}/summary`).

Reuses deterministic resource, physics yield, and AI-corrected yield services along
with Groq model fallback and error handling from `chat_service`. Kept reusable for
API routes and Shadman's MCP tools.
"""

import json
import logging
import uuid
from pathlib import Path
from typing import Any

import groq
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.wording import NAMING_RULE
from app.models.user import User
from app.schemas.aep import SiteYieldOut
from app.schemas.ml import SiteYieldMLOut
from app.schemas.resource import DEMO_DISCLAIMER, SiteResourceOut
from app.schemas.summary import SiteSummaryOut, SummaryLanguage
from app.services import (
    chat_service,
    ml_service,
    resource_service,
    site_service,
    turbine_service,
    yield_service,
)
from app.services.chat_service import ChatUnavailableError

logger = logging.getLogger(__name__)


def build_summary_warnings(
    *,
    physics_yield: SiteYieldOut,
    ml_yield: SiteYieldMLOut,
    training_ws_min_ms: float,
    training_ws_max_ms: float,
) -> list[str]:
    """Build deterministic screening warnings for physics vs AI upper scenario and extrapolation."""
    warnings = [
        (
            "Physics yield is the lower, conservative screening estimate; AI-corrected yield "
            "is an upper-range scenario learned from a small 30-site US demo dataset, not a "
            "prediction or bankable estimate."
        )
    ]
    if ml_yield.extrapolating:
        warnings.append(
            f"Extrapolating: site mean wind speed ({ml_yield.mean_ws_ms} m/s) is outside the "
            f"US training wind-speed range ({training_ws_min_ms}–{training_ws_max_ms} m/s); "
            "treat the AI-corrected upper scenario with extra caution."
        )
    if physics_yield.n_turbines == 0:
        warnings.append(
            "No turbines are currently placed on this site (n_turbines=0), so site AEP is "
            "0.0 MWh while capacity factors reflect per-turbine screening performance."
        )
    return warnings


def build_summary_payload(
    *,
    site_id: uuid.UUID,
    site_name: str,
    lat: float,
    lon: float,
    radius_m: float,
    turbine_class_id: str,
    turbine_class_name: str,
    hub_h_m: float,
    rotor_d_m: float,
    resource: SiteResourceOut,
    physics_yield: SiteYieldOut,
    ml_yield: SiteYieldMLOut,
    training_ws_min_ms: float,
    training_ws_max_ms: float,
    warnings: list[str],
    language: SummaryLanguage,
) -> dict[str, Any]:
    """Assemble the exact JSON payload supplied to Groq for summary generation."""
    return {
        "site": {
            "site_id": str(site_id),
            "name": site_name,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "radius_m": radius_m,
            "turbine_class": {
                "id": turbine_class_id,
                "name": turbine_class_name,
                "rated_power_kw": physics_yield.rated_power_kw,
                "hub_h_m": hub_h_m,
                "rotor_d_m": rotor_d_m,
                "n_turbines": physics_yield.n_turbines,
            },
        },
        "resource": resource.model_dump(mode="json"),
        "physics_yield": physics_yield.model_dump(mode="json"),
        "ml_yield": ml_yield.model_dump(mode="json"),
        "training_ws_range_ms": {
            "min": training_ws_min_ms,
            "max": training_ws_max_ms,
        },
        "warnings": warnings,
        "language": language,
        "disclaimer": DEMO_DISCLAIMER,
    }


def _tuned_prompt_text() -> str:
    """Extra guidance + examples exported by `scripts/optimize_summary.py` (DSPy), if configured.

    Off unless SUMMARY_PROMPT_FILE is set. A set but unreadable file is an error, never a silent
    fall back to the built-in prompt. The built-in strict rules always stay in the prompt.
    """
    path = get_settings().summary_prompt_file
    if not path:
        return ""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        instructions = str(data["instructions"])
        demos = [(str(d["metrics_json"]), str(d["summary"])) for d in data.get("demos", [])]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AppError(
            f"SUMMARY_PROMPT_FILE is set but unusable: {exc}",
            code="SUMMARY_PROMPT_INVALID",
            status_code=500,
        ) from exc
    text = f"\nTuned guidance:\n{instructions}"
    for i, (metrics, summary) in enumerate(demos, 1):
        text += f"\nExample {i} input (JSON): {metrics}\nExample {i} good summary: {summary}"
    return text


def build_summary_messages(
    payload: dict[str, Any], *, language: SummaryLanguage
) -> list[dict[str, str]]:
    """Build system + user messages instructing Groq to use ONLY the supplied numbers."""
    language_instruction = (
        "Write the summary in clear, concise, professional English."
        if language == "en"
        else (
            "Write the summary in clear, natural, professional Bangla (বাংলা, Bengali script). "
            "Keep all supplied numbers and engineering units (m/s, MWh, kW, kg/m³, %) exact, "
            "and convey every screening caveat and the non-bankable disclaimer in Bangla."
        )
    )
    system_prompt = (
        "You are an assistant for AEOLUS, a screening-level wind resource and energy assessment "
        "tool for Bangladesh. Write a concise executive screening summary (1-2 short paragraphs "
        "or brief structured bullets) for the supplied site.\n"
        "Strict rules:\n"
        "- Use ONLY the numbers, site metadata, and caveats supplied in the JSON payload below. "
        "Never invent, estimate, extrapolate, or cite external statistics, financial/LCOE figures, "
        "or unprovided metrics.\n"
        "- Explicitly state that the physics yield is the lower, conservative screening estimate "
        "and the AI-corrected yield is an upper-range scenario learned from a small 30-site US "
        "demo dataset (not a prediction or guarantee), citing the capacity-factor range "
        "(`range_cf.low` to `range_cf.high`) and `factor`.\n"
        "- If `ml_yield.extrapolating` is true, explicitly flag and warn that the site's mean "
        "wind speed is outside the US training range (extrapolating).\n"
        "- Explicitly state that all results are demo screening data, not bankable.\n"
        f"{NAMING_RULE}"
        f"- {language_instruction}"
    ) + _tuned_prompt_text()
    user_prompt = (
        "Generate the executive screening summary strictly from this supplied site data:\n"
        f"{json.dumps(payload, indent=2, ensure_ascii=False)}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _complete_summary(client: groq.Groq, messages: list[dict[str, str]]) -> tuple[str, str]:
    """Call Groq synchronously across configured models in fallback order."""
    failed_models: set[str] = set()
    for model in chat_service.get_models():
        if model in failed_models:
            continue
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                stream=False,
                temperature=0.2,
            )
        except Exception as exc:
            if chat_service.is_retryable_model_error(exc):
                failed_models.add(model)
                logger.warning(
                    "Groq summary model skipped",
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
            logger.info("summary answered", extra={"model": model, "endpoint": "summary"})
            return content.strip(), model
        failed_models.add(model)
        logger.warning("Groq model %s returned empty summary content; trying next model.", model)

    raise ChatUnavailableError(chat_service.ALL_MODELS_FAILED_MESSAGE)


def generate_site_summary(
    db: Session,
    owner: User,
    site_id: uuid.UUID,
    language: SummaryLanguage = "en",
    *,
    client: groq.Groq | None = None,
) -> SiteSummaryOut:
    """Generate an owner-scoped AI screening summary for a site using only supplied metrics."""
    # Verify site ownership first so missing/other-user sites return 404 even without GROQ_API_KEY.
    site = site_service.get_site(db, owner, site_id)
    lat, lon = site_service.point_lat_lon(site.center)
    resource = resource_service.get_resource_for_coords(lat, lon, site_id=site.id)
    physics_yield = yield_service.compute_site_yield(db, site)
    ml_yield = ml_service.compute_site_yield_ml(db, site)
    turbine_cls = turbine_service.get_class(db, site.turbine_class_id)
    artifact = ml_service.load_ml_correction()

    warnings = build_summary_warnings(
        physics_yield=physics_yield,
        ml_yield=ml_yield,
        training_ws_min_ms=artifact.training_ws_min_ms,
        training_ws_max_ms=artifact.training_ws_max_ms,
    )
    payload = build_summary_payload(
        site_id=site.id,
        site_name=site.name,
        lat=lat,
        lon=lon,
        radius_m=site.radius_m,
        turbine_class_id=turbine_cls.id,
        turbine_class_name=turbine_cls.name,
        hub_h_m=turbine_cls.hub_h_m,
        rotor_d_m=turbine_cls.rotor_d_m,
        resource=resource,
        physics_yield=physics_yield,
        ml_yield=ml_yield,
        training_ws_min_ms=artifact.training_ws_min_ms,
        training_ws_max_ms=artifact.training_ws_max_ms,
        warnings=warnings,
        language=language,
    )
    messages = build_summary_messages(payload, language=language)

    groq_client = client if client is not None else chat_service.get_client()
    summary_text, model_used = _complete_summary(groq_client, messages)

    return SiteSummaryOut(
        site_id=site.id,
        site_name=site.name,
        language=language,
        summary=summary_text,
        model_used=model_used,
        warnings=warnings,
        resource=resource,
        physics_yield=physics_yield,
        ml_yield=ml_yield,
        disclaimer=DEMO_DISCLAIMER,
    )
