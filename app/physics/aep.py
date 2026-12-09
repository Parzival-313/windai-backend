"""Screening-level physics Annual Energy Production (AEP) and capacity factor.

Pure Python (no I/O, no external dependencies), reusing `app.physics.power`:

    AEP (MWh/yr) = n_turbines
                   * integral(power_kw(v) * weibull_pdf(v, A, k), 0..35 m/s, step 0.1)
                   * 8760 h
                   * (air_density / 1.225)
                   / 1000
"""

import math
from dataclasses import dataclass

from app.physics.power import TurbineCurve, curve_speeds, power_kw

HOURS_PER_YEAR = 8760.0
STD_AIR_DENSITY = 1.225
INTEGRAL_MAX_SPEED = 35.0
INTEGRAL_STEP = 0.1

GENERIC_V_IN = 3.5
GENERIC_V_RATED = 11.0
GENERIC_V_OUT = 25.0


@dataclass(frozen=True)
class GenericCurve:
    """Generic reference turbine curve parameters satisfying `TurbineCurve`."""

    v_in: float
    v_rated: float
    v_out: float
    rated_kw: float


@dataclass(frozen=True)
class PhysicsYield:
    """Result of a screening-level physics yield calculation."""

    physics_aep_mwh: float
    physics_cf: float
    n_turbines: int
    rated_power_kw: float


def generic_curve(rated_kw: float) -> GenericCurve:
    """Return the generic screening turbine curve (3.5 / 11.0 / 25.0 m/s) for `rated_kw`."""
    return GenericCurve(
        v_in=GENERIC_V_IN,
        v_rated=GENERIC_V_RATED,
        v_out=GENERIC_V_OUT,
        rated_kw=rated_kw,
    )


def weibull_pdf(v: float, a: float, k: float) -> float:
    """2-parameter Weibull probability density function at wind speed `v` (m/s)."""
    if not (math.isfinite(a) and a > 0.0):
        raise ValueError("weibull_a must be a positive finite number")
    if not (math.isfinite(k) and k > 0.0):
        raise ValueError("weibull_k must be a positive finite number")
    if not math.isfinite(v) or v <= 0.0:
        return 0.0
    ratio = v / a
    return (k / a) * (ratio ** (k - 1.0)) * math.exp(-(ratio**k))


def mean_power_kw(
    curve: TurbineCurve,
    weibull_a: float,
    weibull_k: float,
    *,
    air_density: float = STD_AIR_DENSITY,
    step: float = INTEGRAL_STEP,
    max_speed: float = INTEGRAL_MAX_SPEED,
) -> float:
    """Expected electrical power (kW) for one turbine under Weibull wind and air density."""
    if not (math.isfinite(air_density) and air_density > 0.0):
        raise ValueError("air_density must be a positive finite number")
    speeds = curve_speeds(step, max_speed=max_speed)
    ys = [power_kw(curve, v) * weibull_pdf(v, weibull_a, weibull_k) for v in speeds]
    integral_kw = sum(0.5 * (ys[i] + ys[i + 1]) * step for i in range(len(ys) - 1))
    return integral_kw * (air_density / STD_AIR_DENSITY)


def compute_physics_yield(
    *,
    n_turbines: int,
    curve: TurbineCurve,
    weibull_a: float,
    weibull_k: float,
    air_density: float = STD_AIR_DENSITY,
    step: float = INTEGRAL_STEP,
    max_speed: float = INTEGRAL_MAX_SPEED,
) -> PhysicsYield:
    """Compute screening-level physics AEP (MWh/yr) and capacity factor."""
    if n_turbines < 0:
        raise ValueError("n_turbines must be non-negative")
    rated_kw = float(curve.rated_kw)
    if not (math.isfinite(rated_kw) and rated_kw > 0.0):
        raise ValueError("curve.rated_kw must be a positive finite number")

    single_mean_kw = mean_power_kw(
        curve,
        weibull_a,
        weibull_k,
        air_density=air_density,
        step=step,
        max_speed=max_speed,
    )
    physics_cf = single_mean_kw / rated_kw
    physics_aep_mwh = n_turbines * single_mean_kw * HOURS_PER_YEAR / 1000.0
    return PhysicsYield(
        physics_aep_mwh=physics_aep_mwh,
        physics_cf=physics_cf,
        n_turbines=n_turbines,
        rated_power_kw=rated_kw,
    )
