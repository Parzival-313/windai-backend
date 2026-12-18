"""Unit tests for app/physics/aep.py and validation against all 40 reference sites."""

import math

import pytest

from app.physics import aep
from app.physics.power import curve_speeds
from app.services import resource_service


def test_weibull_pdf_zero_and_normalization():
    assert aep.weibull_pdf(0.0, 5.0, 2.0) == 0.0
    assert aep.weibull_pdf(-1.0, 5.0, 2.0) == 0.0
    assert aep.weibull_pdf(math.nan, 5.0, 2.0) == 0.0

    # Integral over 0..50 m/s should be ~1.0
    step = 0.05
    speeds = curve_speeds(step, max_speed=50.0)
    ys = [aep.weibull_pdf(v, 5.3, 2.1) for v in speeds]
    area = sum(0.5 * (ys[i] + ys[i + 1]) * step for i in range(len(ys) - 1))
    assert area == pytest.approx(1.0, rel=1e-3)


@pytest.mark.parametrize(
    ("a", "k"),
    [
        (0.0, 2.0),
        (-5.0, 2.0),
        (math.nan, 2.0),
        (5.0, 0.0),
        (5.0, -1.0),
        (5.0, math.inf),
    ],
)
def test_weibull_pdf_rejects_invalid_params(a, k):
    with pytest.raises(ValueError):
        aep.weibull_pdf(5.0, a, k)


def test_compute_physics_yield_validation():
    curve = aep.generic_curve(2000.0)
    with pytest.raises(ValueError):
        aep.compute_physics_yield(n_turbines=-1, curve=curve, weibull_a=5.0, weibull_k=2.0)
    with pytest.raises(ValueError):
        aep.compute_physics_yield(
            n_turbines=10, curve=curve, weibull_a=5.0, weibull_k=2.0, air_density=0.0
        )
    with pytest.raises(ValueError):
        aep.compute_physics_yield(
            n_turbines=10,
            curve=aep.generic_curve(0.0),
            weibull_a=5.0,
            weibull_k=2.0,
        )


def test_compute_physics_yield_invariants():
    curve = aep.generic_curve(2000.0)

    zero_n = aep.compute_physics_yield(
        n_turbines=0, curve=curve, weibull_a=5.0, weibull_k=2.0, air_density=1.225
    )
    assert zero_n.physics_aep_mwh == 0.0
    assert zero_n.physics_cf > 0.0

    one_x = aep.compute_physics_yield(
        n_turbines=10, curve=curve, weibull_a=5.0, weibull_k=2.0, air_density=1.225
    )
    two_x = aep.compute_physics_yield(
        n_turbines=20, curve=curve, weibull_a=5.0, weibull_k=2.0, air_density=1.225
    )
    assert two_x.physics_aep_mwh == pytest.approx(2.0 * one_x.physics_aep_mwh)
    assert two_x.physics_cf == pytest.approx(one_x.physics_cf)

    low_rho = aep.compute_physics_yield(
        n_turbines=10, curve=curve, weibull_a=5.0, weibull_k=2.0, air_density=1.10
    )
    assert low_rho.physics_aep_mwh == pytest.approx(one_x.physics_aep_mwh * (1.10 / 1.225))
    assert low_rho.physics_cf == pytest.approx(one_x.physics_cf * (1.10 / 1.225))


def test_compute_physics_yield_turbine_class_ordering():
    g36 = aep.GenericCurve(v_in=3.0, v_rated=11.5, v_out=25.0, rated_kw=3600.0)
    g45 = aep.GenericCurve(v_in=3.0, v_rated=11.0, v_out=25.0, rated_kw=4500.0)
    g62 = aep.GenericCurve(v_in=3.0, v_rated=10.5, v_out=25.0, rated_kw=6200.0)

    y36 = aep.compute_physics_yield(
        n_turbines=10, curve=g36, weibull_a=4.8, weibull_k=2.1, air_density=1.14
    )
    y45 = aep.compute_physics_yield(
        n_turbines=10, curve=g45, weibull_a=4.8, weibull_k=2.1, air_density=1.14
    )
    y62 = aep.compute_physics_yield(
        n_turbines=10, curve=g62, weibull_a=4.8, weibull_k=2.1, air_density=1.14
    )
    assert y36.physics_cf < y45.physics_cf < y62.physics_cf
    assert y36.physics_aep_mwh < y45.physics_aep_mwh < y62.physics_aep_mwh


def test_physics_yield_matches_all_40_reference_sites_within_10_percent():
    sites = resource_service.load_reference_sites()
    assert len(sites) == 40

    max_aep_err_pct = 0.0
    max_cf_err_pct = 0.0
    for ref in sites:
        res = aep.compute_physics_yield(
            n_turbines=ref.n_turbines,
            curve=aep.generic_curve(ref.rated_power_kw),
            weibull_a=ref.weibull_a,
            weibull_k=ref.weibull_k,
            air_density=ref.air_density,
        )
        aep_err_pct = abs(res.physics_aep_mwh - ref.physics_aep_mwh) / ref.physics_aep_mwh * 100.0
        cf_err_pct = abs(res.physics_cf - ref.physics_cf) / ref.physics_cf * 100.0
        max_aep_err_pct = max(max_aep_err_pct, aep_err_pct)
        max_cf_err_pct = max(max_cf_err_pct, cf_err_pct)
        assert aep_err_pct < 10.0, f"{ref.code}: AEP err={aep_err_pct:.2f}%"
        assert cf_err_pct < 10.0, f"{ref.code}: CF err={cf_err_pct:.2f}%"

    assert max_aep_err_pct < 10.0
    assert max_cf_err_pct < 10.0
