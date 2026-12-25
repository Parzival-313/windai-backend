"""API & service tests for GET /api/v1/sites/{id}/yield/ml."""

import math
import uuid

import pytest

from app.models.user import User
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import ml_service, site_service

SITES_BASE = "/api/v1/sites"


def test_site_yield_ml_requires_auth(client):
    r = client.get(f"{SITES_BASE}/{uuid.uuid4()}/yield/ml")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_site_yield_ml_unknown_and_bad_id(client, auth_headers):
    r_404 = client.get(f"{SITES_BASE}/{uuid.uuid4()}/yield/ml", headers=auth_headers)
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "SITE_NOT_FOUND"

    r_422 = client.get(f"{SITES_BASE}/not-a-uuid/yield/ml", headers=auth_headers)
    assert r_422.status_code == 422


def test_site_yield_ml_other_users_site_is_404(client, db, auth_headers):
    other = User(email="other-ml@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.45, lon=91.98))

    r = client.get(f"{SITES_BASE}/{theirs.id}/yield/ml", headers=auth_headers)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "SITE_NOT_FOUND"


def test_site_yield_ml_coxs_bazar_upper_scenario_not_extrapolating(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={
            "name": "Cox's Bazar",
            "lat": 21.45,
            "lon": 91.98,
            "radius": 3000,
            "count": 30,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_id = created.json()["id"]

    r_phys = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers)
    assert r_phys.status_code == 200
    phys_body = r_phys.json()

    r = client.get(f"{SITES_BASE}/{site_id}/yield/ml", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    assert set(body.keys()) == {
        "site_id",
        "matched_reference",
        "turbine_class_id",
        "n_turbines",
        "rated_power_kw",
        "mean_ws_ms",
        "physics_aep_mwh",
        "physics_cf",
        "factor",
        "corrected_aep_mwh",
        "corrected_cf",
        "range_cf",
        "extrapolating",
        "model",
        "caveat",
        "disclaimer",
    }
    assert body["site_id"] == site_id
    assert body["matched_reference"] == {
        "code": "cox_bazar",
        "name": "cox_bazar",
        "state": "BD",
        "distance_m": 0.0,
    }
    assert body["turbine_class_id"] == "g36"
    assert body["n_turbines"] == 30
    assert body["rated_power_kw"] == 3600.0
    assert body["mean_ws_ms"] == pytest.approx(4.3148)
    assert body["physics_aep_mwh"] == phys_body["physics_aep_mwh"]
    assert body["physics_cf"] == phys_body["physics_cf"]

    artifact = ml_service.load_ml_correction()
    expected_factor = math.exp(artifact.intercept + artifact.coefficient * 4.3148)
    assert body["factor"] == pytest.approx(round(expected_factor, 6), abs=1e-6)
    assert body["extrapolating"] is False
    assert 0.20 < body["corrected_cf"] < 0.28
    assert body["corrected_aep_mwh"] > body["physics_aep_mwh"]

    assert set(body["range_cf"].keys()) == {"low", "high"}
    assert 0.0 <= body["range_cf"]["low"] < body["corrected_cf"] < body["range_cf"]["high"] <= 1.0
    assert body["range_cf"]["high"] - body["range_cf"]["low"] == pytest.approx(
        2.0 * artifact.loo_mae_cf, abs=1e-5
    )

    assert body["model"] == {
        "trained_on": 30,
        "loo_mae_cf": artifact.loo_mae_cf,
        "physics_mae_cf": artifact.physics_mae_cf,
    }
    assert isinstance(body["caveat"], str) and len(body["caveat"]) > 0
    assert body["disclaimer"] == DEMO_DISCLAIMER


def test_site_yield_ml_sirajganj_flags_extrapolating(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={
            "name": "Sirajganj",
            "lat": 24.45,
            "lon": 89.72,
            "radius": 3000,
            "count": 25,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_id = created.json()["id"]

    r = client.get(f"{SITES_BASE}/{site_id}/yield/ml", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["matched_reference"]["code"] == "sirajganj"
    assert body["mean_ws_ms"] == pytest.approx(3.7482)
    assert body["extrapolating"] is True
    assert body["factor"] > 3.5
    assert body["corrected_cf"] > body["physics_cf"]
    assert body["corrected_aep_mwh"] > body["physics_aep_mwh"]
    assert body["disclaimer"] == DEMO_DISCLAIMER


def test_site_yield_ml_updates_on_model_change_and_zero_turbines(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={
            "name": "Cox's Bazar",
            "lat": 21.45,
            "lon": 91.98,
            "radius": 3000,
            "count": 20,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201
    site_id = created.json()["id"]

    b1 = client.get(f"{SITES_BASE}/{site_id}/yield/ml", headers=auth_headers).json()
    assert (
        client.patch(
            f"{SITES_BASE}/{site_id}", json={"model": "g62"}, headers=auth_headers
        ).status_code
        == 200
    )
    b2 = client.get(f"{SITES_BASE}/{site_id}/yield/ml", headers=auth_headers).json()

    assert b2["factor"] == b1["factor"]
    assert b2["physics_cf"] > b1["physics_cf"]
    assert b2["corrected_cf"] > b1["corrected_cf"]
    assert b2["corrected_aep_mwh"] > b1["corrected_aep_mwh"]

    # Zero turbines -> 0 MWh AEP while keeping valid CF & range
    r_clear = client.put(f"{SITES_BASE}/{site_id}/turbines", json=[], headers=auth_headers)
    assert r_clear.status_code == 200
    b_zero = client.get(f"{SITES_BASE}/{site_id}/yield/ml", headers=auth_headers).json()
    assert b_zero["n_turbines"] == 0
    assert b_zero["physics_aep_mwh"] == 0.0
    assert b_zero["corrected_aep_mwh"] == 0.0
    assert b_zero["physics_cf"] > 0.0
    assert b_zero["corrected_cf"] > 0.0


def test_ml_service_reusable_helpers(db, admin_user):
    site = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Service ML", lat=21.45, lon=91.98, radius=3000, count=20, model="g36"),
    )
    default_ml = ml_service.get_site_yield_ml(db, admin_user, site.id)
    half_ml = ml_service.compute_site_yield_ml(db, site, n_turbines_override=10)

    assert default_ml.n_turbines == 20
    assert half_ml.n_turbines == 10
    assert half_ml.factor == default_ml.factor
    assert half_ml.physics_cf == default_ml.physics_cf
    assert half_ml.corrected_cf == default_ml.corrected_cf
    assert half_ml.corrected_aep_mwh == pytest.approx(default_ml.corrected_aep_mwh / 2.0, abs=0.1)
