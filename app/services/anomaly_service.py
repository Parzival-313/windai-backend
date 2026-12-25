"""Simulated turbine anomaly lab: a labelled synthetic power series + a median/MAD detector.

There is no real SCADA telemetry in this project, so everything here is SIMULATED and says so.
The simulator is deterministic (`random.Random(seed)`, pure Python): the same site, scenario
and seed always give the same series.

Simulation of one turbine of the site's class, per hour t:
    wind_t     = mean_ws * (1 + 0.15 * diurnal_t) + AR(1) noise          (>= 0)
    expected_t = power_curve(wind_t)                                      (kW)
    measured_t = expected_t + N(0, 0.01 * rated_kw)                       (sensor noise)
then a fault is injected into `measured`:
    spike    a few isolated hours where the reading jumps by 50-90 % of rated power
    drift    from mid-series on, the turbine under-performs by a growing fraction (to 35 %)
    dropout  a block of 6 hours where the reading is stuck at 0 kW
    baseline nothing injected (used to count false positives)

Ground truth: an hour is "injected" when the fault changed the reading by at least 5 % of
rated power. That makes precision / recall objective for a simulated series.

Detector (robust, no training): residual r_t = measured_t - expected_t,
    modified z_t = 0.6745 * (r_t - median(r)) / MAD(r),   MAD = median(|r - median(r)|)
and an hour is flagged when |z_t| > threshold (3.5 by default, the usual Iglewicz-Hoaglin cut).
If MAD is 0 the z-score is undefined: the detector reports status "degenerate" and flags
nothing, instead of dividing by zero or inventing a scale.
"""

import math
import random
import statistics
import uuid

from sqlalchemy.orm import Session

from app.models.user import User
from app.physics import power
from app.schemas.anomaly import (
    AnomalyDetectorOut,
    AnomalyLabIn,
    AnomalyLabOut,
    AnomalyPointOut,
    AnomalySummaryOut,
)
from app.services import resource_service, site_service, turbine_service

DETECTOR_NAME = "median/MAD modified z-score (Iglewicz-Hoaglin)"
MAD_SCALE = 0.6745
INJECTION_MIN_FRACTION = 0.05  # of rated power
SENSOR_NOISE_FRACTION = 0.01  # of rated power (1 sigma)
DEGENERATE_NOTE = (
    "MAD of the residuals is 0, so the modified z-score is undefined; nothing flagged."
)


def simulate(
    curve: power.TurbineCurve,
    *,
    mean_ws_ms: float,
    hours: int,
    scenario: str,
    seed: int,
) -> tuple[list[float], list[float], list[float], set[int]]:
    """Return (wind, expected_kw, measured_kw, injected_hours) for one simulated turbine."""
    rng = random.Random(seed)
    rated = float(curve.rated_kw)

    wind: list[float] = []
    noise = 0.0
    sigma_e = 0.12 * mean_ws_ms * math.sqrt(1.0 - 0.9**2)
    for t in range(hours):
        noise = 0.9 * noise + rng.gauss(0.0, sigma_e)
        diurnal = math.sin(2.0 * math.pi * ((t % 24) - 14) / 24.0)
        wind.append(max(0.0, mean_ws_ms * (1.0 + 0.15 * diurnal) + noise))

    expected = [power.power_kw(curve, w) for w in wind]
    base = [e + rng.gauss(0.0, SENSOR_NOISE_FRACTION * rated) for e in expected]
    measured = list(base)

    if scenario == "spike":
        count = max(2, hours // 48)
        for t in rng.sample(range(hours), count):
            magnitude = rng.uniform(0.5, 0.9) * rated
            measured[t] = base[t] + magnitude if expected[t] < 0.5 * rated else base[t] - magnitude
            measured[t] = max(measured[t], 0.0)
    elif scenario == "drift":
        start = hours // 2
        span = max(1, hours - start - 1)
        for t in range(start, hours):
            measured[t] = base[t] * (1.0 - 0.35 * (t - start) / span)
    elif scenario == "dropout":
        start = rng.randrange(0, hours - 6)
        for t in range(start, start + 6):
            measured[t] = 0.0
    elif scenario != "baseline":
        raise ValueError(f"unknown scenario {scenario!r}")

    injected = {
        t for t in range(hours) if abs(measured[t] - base[t]) >= INJECTION_MIN_FRACTION * rated
    }
    return wind, expected, measured, injected


def detect_mad(
    residuals: list[float], threshold: float
) -> tuple[list[float | None], list[bool], AnomalyDetectorOut]:
    """Modified z-scores and flags for `residuals` (see module docstring)."""
    median = statistics.median(residuals)
    mad = statistics.median(abs(r - median) for r in residuals)
    if mad == 0.0:
        detector = AnomalyDetectorOut(
            name=DETECTOR_NAME,
            threshold=threshold,
            median_residual_kw=round(median, 4),
            mad_kw=0.0,
            status="degenerate",
            note=DEGENERATE_NOTE,
        )
        return [None] * len(residuals), [False] * len(residuals), detector
    z = [MAD_SCALE * (r - median) / mad for r in residuals]
    flags = [abs(v) > threshold for v in z]
    detector = AnomalyDetectorOut(
        name=DETECTOR_NAME,
        threshold=threshold,
        median_residual_kw=round(median, 4),
        mad_kw=round(mad, 4),
        status="ok",
    )
    return [round(v, 3) for v in z], flags, detector


def _summary(flagged: set[int], injected: set[int]) -> AnomalySummaryOut:
    tp = len(flagged & injected)
    fp = len(flagged - injected)
    fn = len(injected - flagged)
    return AnomalySummaryOut(
        flagged_count=len(flagged),
        injected_count=len(injected),
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
        precision=round(tp / len(flagged), 4) if flagged else None,
        recall=round(tp / len(injected), 4) if injected else None,
    )


def run_lab(
    *,
    site_id: uuid.UUID,
    curve: power.TurbineCurve,
    turbine_class_id: str,
    mean_ws_ms: float,
    params: AnomalyLabIn,
) -> AnomalyLabOut:
    wind, expected, measured, injected = simulate(
        curve,
        mean_ws_ms=mean_ws_ms,
        hours=params.hours,
        scenario=params.scenario,
        seed=params.seed,
    )
    residuals = [m - e for m, e in zip(measured, expected, strict=True)]
    z, flags, detector = detect_mad(residuals, params.threshold)
    flagged = {t for t, f in enumerate(flags) if f}
    series = [
        AnomalyPointOut(
            hour=t,
            wind_speed_ms=round(wind[t], 3),
            expected_power_kw=round(expected[t], 2),
            measured_power_kw=round(measured[t], 2),
            residual_kw=round(residuals[t], 2),
            z_score=z[t],
            flagged=flags[t],
            injected=t in injected,
        )
        for t in range(params.hours)
    ]
    return AnomalyLabOut(
        site_id=site_id,
        scenario=params.scenario,
        seed=params.seed,
        hours=params.hours,
        turbine_class_id=turbine_class_id,
        rated_power_kw=float(curve.rated_kw),
        reference_mean_ws_ms=round(mean_ws_ms, 3),
        detector=detector,
        summary=_summary(flagged, injected),
        flagged_hours=sorted(flagged),
        injected_hours=sorted(injected),
        series=series,
    )


def run_site_lab(
    db: Session, owner: User, site_id: uuid.UUID, params: AnomalyLabIn
) -> AnomalyLabOut:
    """Owner-scoped entry point: the site's reference wind resource drives the simulation."""
    site = site_service.get_site(db, owner, site_id)
    lat, lon = site_service.point_lat_lon(site.center)
    resource = resource_service.get_resource_for_coords(lat, lon, site_id=site.id)
    cls = turbine_service.get_class(db, site.turbine_class_id)
    return run_lab(
        site_id=site.id,
        curve=cls,
        turbine_class_id=cls.id,
        mean_ws_ms=resource.mean_ws_ms,
        params=params,
    )
