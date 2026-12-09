"""API & service tests for GET /api/v1/sites/{id}/yield."""

import uuid

import pytest

from app.models.user import User
from app.physics import aep
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import resource_service, site_service, turbine_service, yield_service

SITES_BASE = "/api/v1/sites"


def test_site_yield_requires_auth(client):
    r = client.get(f"{SITES_BASE}/{uuid.uuid4()}/yield")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_site_yield_unknown_and_bad_id(client, auth_headers):
    r_404 = client.get(f"{SITES_BASE}/{uuid.uuid4()}/yield", headers=auth_headers)
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "SITE_NOT_FOUND"

    r_422 = client.get(f"{SITES_BASE}/not-a-uuid/yield", headers=auth_headers)
    assert r_422.status_code == 422


def test_site_yield_other_users_site_is_404(client, db, auth_headers):
    other = User(email="other-yield@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.45, lon=91.98))

    r = client.get(f"{SITES_BASE}/{theirs.id}/yield", headers=auth_headers)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "SITE_NOT_FOUND"


def test_site_yield_coxs_bazar_exact_values(client, db, auth_headers):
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

    r = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    assert set(body.keys()) == {
        "site_id",
        "matched_reference",
        "turbine_class_id",
        "n_turbines",
        "rated_power_kw",
        "physics_aep_mwh",
        "physics_cf",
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
    assert body["disclaimer"] == DEMO_DISCLAIMER

    ref, _ = resource_service.find_nearest_reference(21.45, 91.98)
    g36 = turbine_service.get_class(db, "g36")
    expected = aep.compute_physics_yield(
        n_turbines=30,
        curve=g36,
        weibull_a=ref.weibull_a,
        weibull_k=ref.weibull_k,
        air_density=ref.air_density,
    )
    assert body["physics_aep_mwh"] == pytest.approx(round(expected.physics_aep_mwh, 1), abs=0.1)
    assert body["physics_cf"] == pytest.approx(round(expected.physics_cf, 6), abs=1e-6)


def test_site_yield_updates_when_turbine_model_changes(client, auth_headers):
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

    r1 = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers)
    assert r1.status_code == 200
    b1 = r1.json()

    patched = client.patch(
        f"{SITES_BASE}/{site_id}",
        json={"model": "g62"},
        headers=auth_headers,
    )
    assert patched.status_code == 200

    r2 = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers)
    assert r2.status_code == 200
    b2 = r2.json()

    assert b2["turbine_class_id"] == "g62"
    assert b2["rated_power_kw"] == 6200.0
    assert b2["physics_cf"] > b1["physics_cf"]
    assert b2["physics_aep_mwh"] > b1["physics_aep_mwh"]


def test_site_yield_uses_placed_turbines_and_handles_zero(client, auth_headers):
    # Tight 500 m radius cannot fit 50 g45 turbines -> placed < requested
    created = client.post(
        SITES_BASE,
        json={
            "name": "Tight Site",
            "lat": 21.45,
            "lon": 91.98,
            "radius": 500,
            "count": 50,
            "model": "g45",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_data = created.json()
    placed = site_data["layoutInfo"]["placed"]
    assert placed < 50

    site_id = site_data["id"]
    r = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["n_turbines"] == placed

    # Clearing all turbines results in 0 MWh AEP while keeping valid physics_cf
    cleared = client.put(f"{SITES_BASE}/{site_id}/turbines", json=[], headers=auth_headers)
    assert cleared.status_code == 200
    r_zero = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers)
    assert r_zero.status_code == 200
    body_zero = r_zero.json()
    assert body_zero["n_turbines"] == 0
    assert body_zero["physics_aep_mwh"] == 0.0
    assert body_zero["physics_cf"] > 0.0


def test_yield_service_reusable_helpers(db, admin_user):
    site = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Service Yield", lat=21.45, lon=91.98, radius=3000, count=20, model="g36"),
    )
    y_default = yield_service.get_site_yield(db, admin_user, site.id)
    y_half = yield_service.compute_site_yield(db, site, n_turbines_override=10)
    assert y_default.n_turbines == 20
    assert y_half.n_turbines == 10
    assert y_half.physics_cf == y_default.physics_cf
    assert y_half.physics_aep_mwh == pytest.approx(y_default.physics_aep_mwh / 2.0, abs=0.1)
