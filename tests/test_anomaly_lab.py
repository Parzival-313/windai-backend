"""Simulated anomaly lab: deterministic simulator, median/MAD detector, REST route."""

import uuid
from types import SimpleNamespace

import pytest

from app.schemas.anomaly import SIMULATION_NOTICE, AnomalyLabIn
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import anomaly_service

SITES_BASE = "/api/v1/sites"
CURVE = SimpleNamespace(v_in=3.0, v_rated=12.0, v_out=25.0, rated_kw=3600.0)
SITE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


def _lab(scenario: str, *, seed: int = 42, mean_ws: float = 6.5, hours: int = 168, threshold=3.5):
    return anomaly_service.run_lab(
        site_id=SITE_ID,
        curve=CURVE,
        turbine_class_id="g36",
        mean_ws_ms=mean_ws,
        params=AnomalyLabIn(scenario=scenario, seed=seed, hours=hours, threshold=threshold),
    )


def test_same_seed_gives_identical_series_and_different_seed_does_not():
    a, b, c = _lab("spike", seed=7), _lab("spike", seed=7), _lab("spike", seed=8)
    assert a.model_dump() == b.model_dump()
    assert a.series != c.series


@pytest.mark.parametrize("seed", [1, 2, 3, 42])
def test_baseline_has_no_injected_faults_and_no_false_alarms(seed):
    out = _lab("baseline", seed=seed)
    assert out.injected_hours == []
    assert out.flagged_hours == []
    assert out.summary.precision is None and out.summary.recall is None


@pytest.mark.parametrize("seed", [1, 2, 3, 42])
def test_spikes_are_all_found_with_no_false_positives(seed):
    out = _lab("spike", seed=seed)
    assert out.summary.injected_count >= 2
    assert out.summary.precision == 1.0 and out.summary.recall == 1.0
    assert out.flagged_hours == out.injected_hours


def test_dropout_block_is_found():
    out = _lab("dropout", seed=42)
    assert out.summary.injected_count == 6
    assert out.summary.recall == 1.0
    hours = out.injected_hours
    assert hours == list(range(hours[0], hours[0] + 6))  # one contiguous block


def test_drift_only_affects_the_second_half_and_is_detected_late():
    out = _lab("drift", seed=42, mean_ws=8.0)
    half = out.hours // 2
    assert all(h >= half for h in out.injected_hours)
    assert all(h >= half for h in out.flagged_hours)
    # Honest limit: slow drift is only caught once it is large, so recall is partial.
    assert 0.0 < out.summary.recall < 1.0
    assert out.summary.precision == 1.0


def test_detector_formula_on_a_hand_calculated_example():
    # residuals sorted: -2 -1 0 1 100 -> median 0; |r - median| sorted: 0 1 1 2 100 -> MAD 1
    z, flags, detector = anomaly_service.detect_mad([-2.0, -1.0, 0.0, 1.0, 100.0], 3.5)
    assert detector.median_residual_kw == 0.0 and detector.mad_kw == 1.0
    assert z[-1] == pytest.approx(0.6745 * 100.0, abs=1e-3)
    assert z[0] == pytest.approx(-0.6745 * 2.0, abs=1e-3)
    assert flags == [False, False, False, False, True]


def test_degenerate_mad_reports_status_and_flags_nothing():
    z, flags, detector = anomaly_service.detect_mad([2.0] * 10, 3.5)
    assert detector.status == "degenerate" and detector.note
    assert z == [None] * 10 and flags == [False] * 10


def test_unknown_scenario_is_rejected_by_the_simulator():
    with pytest.raises(ValueError):
        anomaly_service.simulate(CURVE, mean_ws_ms=6.0, hours=48, scenario="meteor", seed=1)


# --- REST ----------------------------------------------------------------------------


def _create_site(client, headers) -> dict:
    r = client.post(
        SITES_BASE,
        json={
            "name": "Anomaly Site",
            "lat": 21.45,
            "lon": 91.98,
            "radius": 2500,
            "count": 4,
            "model": "g36",
            "layoutDir": 210,
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_anomaly_lab_route_is_simulated_labelled_and_owner_scoped(client, auth_headers):
    site = _create_site(client, auth_headers)
    r = client.post(
        f"{SITES_BASE}/{site['id']}/anomaly-lab",
        json={"scenario": "spike", "hours": 96, "seed": 5},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["simulated"] is True
    assert body["notice"] == SIMULATION_NOTICE
    assert body["disclaimer"] == DEMO_DISCLAIMER
    assert body["turbine_class_id"] == "g36"
    assert len(body["series"]) == 96
    assert body["summary"]["precision"] == 1.0

    other = client.post(f"{SITES_BASE}/{uuid.uuid4()}/anomaly-lab", json={}, headers=auth_headers)
    assert other.status_code == 404
    assert other.json()["error"]["code"] == "SITE_NOT_FOUND"


def test_anomaly_lab_requires_auth_and_validates_input(client, auth_headers):
    site = _create_site(client, auth_headers)
    url = f"{SITES_BASE}/{site['id']}/anomaly-lab"
    assert client.post(url, json={}).status_code == 401
    for bad in ({"hours": 10}, {"scenario": "meteor"}, {"threshold": 0}, {"extra": 1}):
        r = client.post(url, json=bad, headers=auth_headers)
        assert r.status_code == 422, bad
        assert r.json()["error"]["code"] == "VALIDATION_ERROR"
