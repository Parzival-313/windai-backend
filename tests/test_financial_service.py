"""Unit tests for pure-Python financial screening calculations (PB2)."""

import pytest

from app.schemas.advisor import ASSUMPTION_LABEL, FinancialAssumptionsOverride
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import financial_service


def test_load_default_assumptions_matches_approved_placeholders():
    financial_service.load_default_assumptions.cache_clear()
    defaults = financial_service.load_default_assumptions()

    assert defaults.capex_bdt_per_mw == 180_000_000.0
    assert defaults.fixed_opex_bdt_per_mw_year == 4_500_000.0
    assert defaults.variable_opex_bdt_per_mwh == 0.0
    assert defaults.tariff_bdt_per_mwh == 12_000.0
    assert defaults.discount_rate == 0.10
    assert defaults.project_life_years == 20
    assert defaults.degradation_per_year == 0.005


def test_hand_calculated_lcoe_and_npv_exact_arithmetic():
    """Verify LCOE and NPV against an explicit step-by-step hand calculation.

    Inputs:
        n_turbines = 5, rated_power_kw = 2000.0  => capacity_mw = 10.0 MW
        capex_bdt_per_mw = 100,000,000           => Capex = 1,000,000,000.00 BDT
        fixed_opex_bdt_per_mw_year = 2,000,000   => Fixed Opex = 20,000,000.00 BDT/yr
        variable_opex_bdt_per_mwh = 500
        tariff_bdt_per_mwh = 15,000
        discount_rate = 0.10, project_life_years = 3, degradation_per_year = 0.02

    Physics AEP = 10,000 MWh:
        t=1: E_1 = 10,000.0, Opex_1 = 25,000,000, Rev_1 = 150,000,000, Net_1 = 125,000,000
             PV(Net_1) = 125,000,000 / 1.1   = 113,636,363.63636364
             PV(Opex_1) = 25,000,000 / 1.1   =  22,727,272.72727273
             PV(E_1)    = 10,000.0   / 1.1   =       9,090.90909091
        t=2: E_2 =  9,800.0, Opex_2 = 24,900,000, Rev_2 = 147,000,000, Net_2 = 122,100,000
             PV(Net_2) = 122,100,000 / 1.21  = 100,909,090.90909090
             PV(Opex_2) = 24,900,000 / 1.21  =  20,578,512.39669421
             PV(E_2)    =  9,800.0   / 1.21  =       8,099.17355372
        t=3: E_3 =  9,604.0, Opex_3 = 24,802,000, Rev_3 = 144,060,000, Net_3 = 119,258,000
             PV(Net_3) = 119,258,000 / 1.331 =  89,600,300.52592036
             PV(Opex_3) = 24,802,000 / 1.331 =  18,634,109.69196093
             PV(E_3)    =  9,604.0   / 1.331 =       7,215.62734786
        NPV  = -1,000,000,000 + 304,145,755.0713749 = -695,854,244.93
        LCOE = (1,000,000,000 + 61,939,894.81592787) / 24,405.70999248685 = 43,511.94

    ML AEP = 25,000 MWh:
        t=1: E_1 = 25,000.0, Opex_1 = 32,500,000, Rev_1 = 375,000,000, Net_1 = 342,500,000
        t=2: E_2 = 24,500.0, Opex_2 = 32,250,000, Rev_2 = 367,500,000, Net_2 = 335,250,000
        t=3: E_3 = 24,010.0, Opex_3 = 32,005,000, Rev_3 = 360,150,000, Net_3 = 328,145,000
        PV(Net)  = 342,500,000/1.1 + 335,250,000/1.21 + 328,145,000/1.331 = 834,969,947.4079639
        PV(Opex) =  32,500,000/1.1 +  32,250,000/1.21 +  32,005,000/1.331 =  80,244,177.31029302
        PV(E)    = 25,000/1.1 + 24,500/1.21 + 24,010/1.331 = 61,014.274981217125
        NPV      = -1,000,000,000 + 834,969,947.4079639 = -165,030,052.59
        LCOE     = (1,000,000,000 + 80,244,177.31029302) / 61,014.274981217125 = 17,704.78
    """
    overrides = FinancialAssumptionsOverride(
        capex_bdt_per_mw=100_000_000.0,
        fixed_opex_bdt_per_mw_year=2_000_000.0,
        variable_opex_bdt_per_mwh=500.0,
        tariff_bdt_per_mwh=15_000.0,
        discount_rate=0.10,
        project_life_years=3,
        degradation_per_year=0.02,
    )
    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=10_000.0,
        ml_aep_mwh=25_000.0,
        n_turbines=5,
        rated_power_kw=2000.0,
        overrides=overrides,
    )

    assert out.currency == "BDT"
    assert out.capacity_mw == 10.0
    assert out.assumption_label == ASSUMPTION_LABEL
    assert out.disclaimer == DEMO_DISCLAIMER

    assert out.physics.npv_bdt == -695_854_244.93
    assert out.physics.lcoe_bdt_per_mwh == 43_511.94
    assert out.physics.lcoe_note is None

    assert out.ml.npv_bdt == -165_030_052.59
    assert out.ml.lcoe_bdt_per_mwh == 17_704.78
    assert out.ml.lcoe_note is None


def test_zero_and_negative_aep_returns_null_lcoe_with_reason():
    overrides = FinancialAssumptionsOverride(
        capex_bdt_per_mw=100_000_000.0,
        fixed_opex_bdt_per_mw_year=2_000_000.0,
        variable_opex_bdt_per_mwh=0.0,
        tariff_bdt_per_mwh=10_000.0,
        discount_rate=0.0,
        project_life_years=2,
        degradation_per_year=0.0,
    )

    # Zero turbines -> capacity_mw = 0, both AEP = 0 -> LCOE is None, NPV = 0.0
    zero_turbines = financial_service.evaluate_site_financials(
        physics_aep_mwh=0.0,
        ml_aep_mwh=0.0,
        n_turbines=0,
        rated_power_kw=3600.0,
        overrides=overrides,
    )
    assert zero_turbines.capacity_mw == 0.0
    assert zero_turbines.physics.lcoe_bdt_per_mwh is None
    assert zero_turbines.physics.lcoe_note == financial_service.ZERO_AEP_LCOE_NOTE
    assert zero_turbines.physics.npv_bdt == 0.0
    assert zero_turbines.ml.lcoe_bdt_per_mwh is None
    assert zero_turbines.ml.lcoe_note == financial_service.ZERO_AEP_LCOE_NOTE
    assert zero_turbines.ml.npv_bdt == 0.0

    # Positive capacity with 0 physics AEP and negative ML AEP -> LCOE None with reason, NPV < 0
    zero_aep_with_cap = financial_service.evaluate_site_financials(
        physics_aep_mwh=0.0,
        ml_aep_mwh=-100.0,
        n_turbines=1,
        rated_power_kw=1000.0,
        overrides=overrides,
    )
    assert zero_aep_with_cap.capacity_mw == 1.0
    # Capex = 100M, Opex = 2M * 2 = 4M => NPV = -104M
    assert zero_aep_with_cap.physics.lcoe_bdt_per_mwh is None
    assert zero_aep_with_cap.physics.lcoe_note is not None
    assert zero_aep_with_cap.physics.npv_bdt == -104_000_000.0
    assert zero_aep_with_cap.ml.lcoe_bdt_per_mwh is None
    assert zero_aep_with_cap.ml.lcoe_note is not None
    assert zero_aep_with_cap.ml.npv_bdt == -104_000_000.0


def test_discount_rate_zero_undiscounted_exact():
    """At discount_rate = 0.0, (1 + 0)^t = 1.0 (exact undiscounted sum).

    1 MW, Capex=50M, FixedOpex=1M/yr, VarOpex=0, Tariff=10,000, N=2, d=0:
        Physics AEP = 3,000 MWh/yr => total E = 6,000, Rev = 60M, Opex = 2M
            NPV = -50M + (60M - 2M) = +8,000,000.00
            LCOE = (50M + 2M) / 6,000 = 8,666.67
        ML AEP = 6,000 MWh/yr => total E = 12,000, Rev = 120M, Opex = 2M
            NPV = -50M + (120M - 2M) = +68,000,000.00
            LCOE = (50M + 2M) / 12,000 = 4,333.33
    """
    overrides = FinancialAssumptionsOverride(
        capex_bdt_per_mw=50_000_000.0,
        fixed_opex_bdt_per_mw_year=1_000_000.0,
        variable_opex_bdt_per_mwh=0.0,
        tariff_bdt_per_mwh=10_000.0,
        discount_rate=0.0,
        project_life_years=2,
        degradation_per_year=0.0,
    )
    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=3_000.0,
        ml_aep_mwh=6_000.0,
        n_turbines=1,
        rated_power_kw=1000.0,
        overrides=overrides,
    )

    assert out.physics.npv_bdt == 8_000_000.0
    assert out.physics.lcoe_bdt_per_mwh == 8_666.67
    assert out.ml.npv_bdt == 68_000_000.0
    assert out.ml.lcoe_bdt_per_mwh == 4_333.33


def test_capacity_mw_derivation_and_no_dscr():
    assert financial_service.compute_capacity_mw(10, 3600.0) == 36.0
    assert financial_service.compute_capacity_mw(0, 3600.0) == 0.0

    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=50_000.0,
        ml_aep_mwh=120_000.0,
        n_turbines=10,
        rated_power_kw=3600.0,
    )
    dumped = out.model_dump(mode="json")
    serialized = str(dumped).lower()
    assert "dscr" not in serialized


# --- IRR (pure-Python bisection) -----------------------------------------------------


def test_irr_single_period_is_exact():
    assert financial_service.irr_from_cashflows([-100.0, 110.0]) == pytest.approx(0.10, abs=1e-6)


def test_irr_two_period_hand_calculated():
    # 60/(1+r) + 60/(1+r)^2 = 100  ->  1/(1+r) = (-60 + sqrt(27600)) / 120  ->  r = 0.130662...
    x = (-60.0 + 27_600.0**0.5) / 120.0
    expected = 1.0 / x - 1.0
    assert financial_service.irr_from_cashflows([-100.0, 60.0, 60.0]) == pytest.approx(
        expected, abs=1e-6
    )


def test_irr_is_the_rate_where_npv_is_zero():
    cashflows = [-1_000.0, 200.0, 300.0, 400.0, 500.0]
    irr = financial_service.irr_from_cashflows(cashflows)
    assert irr is not None
    assert financial_service._npv_at(cashflows, irr) == pytest.approx(0.0, abs=1e-4)


def test_irr_none_without_sign_change():
    assert financial_service.irr_from_cashflows([-100.0, 0.0, 0.0]) is None  # never pays back
    assert financial_service.irr_from_cashflows([-100.0, 1.0, 1.0]) is None  # IRR below -50 %
    assert financial_service.irr_from_cashflows([100.0, 50.0]) is None  # no outlay
    assert financial_service.irr_from_cashflows([]) is None


def test_scenario_irr_consistent_with_npv_at_irr():
    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=50_000.0, ml_aep_mwh=120_000.0, n_turbines=10, rated_power_kw=3600.0
    )
    for scenario in (out.physics, out.ml):
        if scenario.irr is not None:
            assert scenario.irr_note is None
        else:
            assert scenario.irr_note == financial_service.IRR_NO_SOLUTION_NOTE
    # More energy for the same capex -> a higher return.
    assert out.physics.irr is not None and out.ml.irr is not None
    assert out.ml.irr > out.physics.irr


def test_zero_aep_has_no_irr_and_says_why():
    out = financial_service.evaluate_site_financials(
        physics_aep_mwh=0.0, ml_aep_mwh=0.0, n_turbines=0, rated_power_kw=3600.0
    )
    assert out.physics.irr is None
    assert out.physics.irr_note == financial_service.IRR_ZERO_AEP_NOTE
