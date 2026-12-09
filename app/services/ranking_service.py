"""Bangladesh reference site ranking service (B1).

Ranks the 10 unlabelled Bangladesh reference sites from ``app/data/reference_sites.json``
under a chosen ``TurbineClass`` using pure-Python physics yield (``app.physics.aep``)
and the US-trained log-linear ML correction (``app.services.ml_service``).
Reusable across API routes, chat tools, and Shadman's MCP server.
"""

from sqlalchemy.orm import Session

from app.physics import aep
from app.schemas.ml import MLModelInfoOut, RangeCfOut
from app.schemas.ranking import BangladeshRankingOut, RankedSiteOut, RankMetric
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import ml_service, resource_service, site_service, turbine_service

DEFAULT_SORT_BY: RankMetric = "physics_cf"
DEFAULT_TURBINE_CLASS_ID: str = site_service.BD_SEED_MODEL
VALID_RANK_METRICS: frozenset[str] = frozenset(
    {"physics_cf", "corrected_cf", "mean_ws_ms", "physics_aep_mwh", "corrected_aep_mwh"}
)


def rank_bangladesh_sites(
    db: Session,
    *,
    sort_by: RankMetric = DEFAULT_SORT_BY,
    turbine_class_id: str = DEFAULT_TURBINE_CLASS_ID,
) -> BangladeshRankingOut:
    """Rank all 10 Bangladesh reference sites by ``sort_by`` under ``turbine_class_id``."""
    if sort_by not in VALID_RANK_METRICS:
        raise ValueError(f"Unsupported sort_by metric: {sort_by}")

    cls = turbine_service.get_class(db, turbine_class_id)
    bd_sites = resource_service.list_reference_sites(state="BD")
    artifact = ml_service.load_ml_correction()

    scored: list[tuple[tuple[float, float, float, str], RankedSiteOut]] = []
    for ref in bd_sites:
        phys = aep.compute_physics_yield(
            n_turbines=ref.n_turbines,
            curve=cls,
            weibull_a=ref.weibull_a,
            weibull_k=ref.weibull_k,
            air_density=ref.air_density,
        )
        pred = ml_service.predict_ml_correction(
            physics_cf=phys.physics_cf,
            mean_ws_ms=ref.mean_ws_ms,
            artifact=artifact,
        )
        corrected_aep_mwh = (
            phys.n_turbines * phys.rated_power_kw * pred.corrected_cf * aep.HOURS_PER_YEAR / 1000.0
        )
        raw_metrics = {
            "physics_cf": phys.physics_cf,
            "corrected_cf": pred.corrected_cf,
            "mean_ws_ms": ref.mean_ws_ms,
            "physics_aep_mwh": phys.physics_aep_mwh,
            "corrected_aep_mwh": corrected_aep_mwh,
        }
        sort_key = (
            -raw_metrics[sort_by],
            -phys.physics_cf,
            -ref.mean_ws_ms,
            ref.code,
        )
        item = RankedSiteOut(
            rank=0,
            code=ref.code,
            name=site_service.BD_SITE_NAMES.get(ref.code, ref.name),
            state=ref.state,
            lat=ref.lat,
            lon=ref.lon,
            n_turbines=phys.n_turbines,
            turbine_class_id=cls.id,
            rated_power_kw=phys.rated_power_kw,
            mean_ws_ms=ref.mean_ws_ms,
            weibull_a=ref.weibull_a,
            weibull_k=ref.weibull_k,
            air_density=ref.air_density,
            physics_aep_mwh=round(phys.physics_aep_mwh, 1),
            physics_cf=round(phys.physics_cf, 6),
            factor=round(pred.factor, 6),
            corrected_aep_mwh=round(corrected_aep_mwh, 1),
            corrected_cf=round(pred.corrected_cf, 6),
            range_cf=RangeCfOut(
                low=round(pred.range_cf_low, 6),
                high=round(pred.range_cf_high, 6),
            ),
            extrapolating=pred.extrapolating,
        )
        scored.append((sort_key, item))

    scored.sort(key=lambda pair: pair[0])
    ranked_sites = [
        item.model_copy(update={"rank": idx})
        for idx, (_, item) in enumerate(scored, start=1)
    ]

    return BangladeshRankingOut(
        count=len(ranked_sites),
        sort_by=sort_by,
        turbine_class_id=cls.id,
        rated_power_kw=float(cls.rated_kw),
        sites=ranked_sites,
        model=MLModelInfoOut(
            trained_on=artifact.trained_on,
            loo_mae_cf=artifact.loo_mae_cf,
            physics_mae_cf=artifact.physics_mae_cf,
        ),
        caveat=artifact.caveat,
        disclaimer=DEMO_DISCLAIMER,
    )
