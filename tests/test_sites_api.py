"""API tests for /api/v1/sites against the local test database (never Neon)."""

import uuid

import pytest
from sqlalchemy import func, select

from app import cli
from app.models.site import Site, Turbine
from app.models.user import User
from app.physics.layout import generate_layout
from app.schemas.sites import SiteCreate
from app.services import site_service

BASE = "/api/v1/sites"
SITE = {
    "name": "Test Site",
    "lat": 21.5,
    "lon": 91.9,
    "radius": 1800,
    "count": 12,
    "model": "g45",
    "layoutDir": 270,
}


def _err(r) -> dict:
    body = r.json()
    assert set(body["error"]) == {"code", "message", "details"}
    return body["error"]


def _fields(r) -> list[str]:
    assert r.status_code == 422, r.text
    err = _err(r)
    assert err["code"] == "VALIDATION_ERROR"
    return [f["field"] for f in err["details"]["fields"]]


@pytest.fixture
def site(client, auth_headers) -> dict:
    r = client.post(BASE, json=SITE, headers=auth_headers)
    assert r.status_code == 201, r.text
    return r.json()


def _url(site: dict, suffix: str = "") -> str:
    return f"{BASE}/{site['id']}{suffix}"


# --- auth --------------------------------------------------------------------------

_ID = str(uuid.uuid4())


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", ""),
        ("POST", ""),
        ("GET", f"/{_ID}"),
        ("GET", f"/{_ID}/resource"),
        ("PATCH", f"/{_ID}"),
        ("DELETE", f"/{_ID}"),
        ("GET", f"/{_ID}/turbines"),
        ("PUT", f"/{_ID}/turbines"),
        ("POST", f"/{_ID}/layout/generate"),
        ("PATCH", f"/{_ID}/turbines/T01"),
    ],
)
def test_every_endpoint_requires_auth(client, db, method, path):
    r = client.request(method, BASE + path, json={})
    assert r.status_code == 401
    assert _err(r)["code"] == "NOT_AUTHENTICATED"


# --- create ------------------------------------------------------------------------


def test_create_returns_site_with_backend_generated_layout(site):
    assert site["name"] == "Test Site"
    assert (site["lat"], site["lon"], site["radius"], site["count"]) == (21.5, 91.9, 1800, 12)
    assert (site["model"], site["layoutDir"], site["layoutAligned"]) == ("g45", 270, False)
    assert site["color"] == "#36cfc0"  # first site -> first colour
    assert site["warnings"] == []
    assert site["layoutInfo"] == {
        "spacing": [4, 7],
        "placed": 12,
        "requested": 12,
        "relaxed": False,
    }
    assert set(site) >= {"id", "createdAt", "updatedAt", "turbines"}

    # Same as the pure generator (D = 145 for g45), bit for bit after the PostGIS round trip.
    expected = generate_layout(
        lat=21.5, lon=91.9, radius_m=1800, count=12, rotor_d_m=145, layout_dir_deg=270
    )
    assert site["turbines"] == [
        {"id": t.label, "lat": t.lat, "lon": t.lon, "manual": False, "outside": False}
        for t in expected.turbines
    ]


def test_create_uses_frontend_defaults(client, auth_headers):
    r = client.post(BASE, json={"lat": 21.5, "lon": 91.9}, headers=auth_headers)
    assert r.status_code == 201, r.text
    s = r.json()
    assert (s["name"], s["radius"], s["count"], s["model"], s["layoutDir"]) == (
        "New site",
        1800,
        12,
        "g45",
        270,
    )


def test_colours_cycle_through_the_palette(client, auth_headers):
    colours = [
        client.post(BASE, json={"lat": 21.5, "lon": 91.9, "count": 1}, headers=auth_headers).json()[
            "color"
        ]
        for _ in range(7)
    ]
    assert colours == list(site_service.SITE_COLORS) + [site_service.SITE_COLORS[0]]


def test_outside_study_region_is_a_warning_not_an_error(client, auth_headers):
    r = client.post(BASE, json={**SITE, "lat": 0.0, "lon": 0.0}, headers=auth_headers)
    assert r.status_code == 201
    assert [w["code"] for w in r.json()["warnings"]] == ["OUTSIDE_STUDY_REGION"]


def test_too_small_site_places_fewer_turbines(client, auth_headers):
    r = client.post(
        BASE, json={**SITE, "radius": 500, "count": 80, "model": "g62"}, headers=auth_headers
    )
    info = r.json()["layoutInfo"]
    assert info["placed"] < info["requested"] == 80
    assert info["relaxed"] is True


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"radius": 400}, "radius"),
        ({"radius": 6001}, "radius"),
        ({"radius": 1800.5}, "radius"),
        ({"count": 0}, "count"),
        ({"count": 81}, "count"),
        ({"lat": 85.1}, "lat"),
        ({"lon": -180.5}, "lon"),
        ({"layoutDir": 360}, "layoutDir"),
        ({"layoutDir": -1}, "layoutDir"),
        ({"name": "   "}, "name"),
        ({"name": "x" * 49}, "name"),
        ({"radiusM": 2000}, "radiusM"),
    ],
)
def test_create_validation(client, auth_headers, patch, field):
    r = client.post(BASE, json={**SITE, **patch}, headers=auth_headers)
    assert _fields(r) == [field]


def test_create_requires_lat_and_lon(client, auth_headers):
    r = client.post(BASE, json={"name": "x"}, headers=auth_headers)
    assert sorted(_fields(r)) == ["lat", "lon"]


def test_create_unknown_turbine_class(client, auth_headers):
    r = client.post(BASE, json={**SITE, "model": "g99"}, headers=auth_headers)
    assert _fields(r) == ["model"]
    assert _err(r)["details"]["fields"][0]["type"] == "unknown_turbine_class"


def test_name_is_trimmed(client, auth_headers):
    r = client.post(BASE, json={**SITE, "name": "  Kutubdia  "}, headers=auth_headers)
    assert r.json()["name"] == "Kutubdia"


# --- read --------------------------------------------------------------------------


def test_list_and_get(client, auth_headers, site):
    second = client.post(BASE, json={**SITE, "name": "Second"}, headers=auth_headers).json()
    r = client.get(BASE, headers=auth_headers)
    assert r.status_code == 200
    assert [s["name"] for s in r.json()] == ["Test Site", "Second"]
    assert r.json()[1]["turbines"] == second["turbines"]

    r = client.get(_url(site), headers=auth_headers)
    assert r.status_code == 200 and r.json() == site


def test_unknown_site_is_404(client, auth_headers):
    r = client.get(f"{BASE}/{uuid.uuid4()}", headers=auth_headers)
    assert r.status_code == 404
    assert _err(r)["code"] == "SITE_NOT_FOUND"


def test_bad_site_id_is_422(client, auth_headers):
    r = client.get(f"{BASE}/not-a-uuid", headers=auth_headers)
    assert r.status_code == 422


def test_other_users_site_is_invisible(client, db, auth_headers):
    other = User(email="other@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.5, lon=91.9))

    assert client.get(BASE, headers=auth_headers).json() == []
    for method in ("GET", "DELETE"):
        r = client.request(method, f"{BASE}/{theirs.id}", headers=auth_headers)
        assert r.status_code == 404 and _err(r)["code"] == "SITE_NOT_FOUND"


# --- patch -------------------------------------------------------------------------


def _drag(client, auth_headers, site, label="T03", d_lat=0.002, d_lon=0.0) -> dict:
    t = next(t for t in site["turbines"] if t["id"] == label)
    r = client.patch(
        _url(site, f"/turbines/{label}"),
        json={"lat": t["lat"] + d_lat, "lon": t["lon"] + d_lon},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_patch_name_only_keeps_layout(client, auth_headers, site):
    r = client.patch(_url(site), json={"name": "Renamed", "color": "#ff7a90"}, headers=auth_headers)
    assert r.status_code == 200
    s = r.json()
    assert (s["name"], s["color"]) == ("Renamed", "#ff7a90")
    assert s["turbines"] == site["turbines"]
    assert s["updatedAt"] > site["updatedAt"]


def test_patch_radius_regenerates_keeping_dragged(client, auth_headers, site):
    moved = _drag(client, auth_headers, site)
    r = client.patch(_url(site), json={"radius": 2600}, headers=auth_headers)
    s = r.json()
    t03 = next(t for t in s["turbines"] if t["id"] == "T03")
    assert t03["manual"] is True and (t03["lat"], t03["lon"]) == (moved["lat"], moved["lon"])
    assert s["turbines"] != site["turbines"]
    assert s["layoutInfo"]["placed"] == 12


def test_patch_count_and_model_regenerate(client, auth_headers, site):
    s = client.patch(_url(site), json={"count": 20, "model": "g62"}, headers=auth_headers).json()
    assert (s["count"], s["model"], len(s["turbines"])) == (20, "g62", s["layoutInfo"]["placed"])
    expected = generate_layout(
        lat=21.5, lon=91.9, radius_m=1800, count=20, rotor_d_m=170, layout_dir_deg=270
    )
    assert [(t["lat"], t["lon"]) for t in s["turbines"]] == [
        (t.lat, t.lon) for t in expected.turbines
    ]


def test_patch_location_clears_dragged_turbines(client, auth_headers, site):
    _drag(client, auth_headers, site)
    s = client.patch(_url(site), json={"lat": 21.6}, headers=auth_headers).json()
    assert s["lat"] == 21.6 and s["lon"] == 91.9
    assert not any(t["manual"] for t in s["turbines"])


def test_patch_same_location_keeps_dragged_turbines(client, auth_headers, site):
    _drag(client, auth_headers, site)
    s = client.patch(
        _url(site), json={"lat": site["lat"], "lon": site["lon"]}, headers=auth_headers
    ).json()
    assert any(t["manual"] for t in s["turbines"])


def test_patch_layout_dir_unaligns(client, auth_headers, site):
    s = client.patch(_url(site), json={"layoutAligned": True}, headers=auth_headers).json()
    assert s["layoutAligned"] is True
    s = client.patch(_url(site), json={"layoutDir": 200}, headers=auth_headers).json()
    assert (s["layoutDir"], s["layoutAligned"]) == (200, False)
    s = client.patch(
        _url(site), json={"layoutDir": 210, "layoutAligned": True}, headers=auth_headers
    ).json()
    assert (s["layoutDir"], s["layoutAligned"]) == (210, True)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"radius": None}, "radius"),
        ({"name": None}, "name"),
        ({"radius": 100}, "radius"),
        ({"color": "red"}, "color"),
        ({"model": "nope"}, "model"),
        ({"turbines": []}, "turbines"),
    ],
)
def test_patch_validation(client, auth_headers, site, body, field):
    assert _fields(client.patch(_url(site), json=body, headers=auth_headers)) == [field]


def test_patch_unknown_site(client, auth_headers):
    r = client.patch(f"{BASE}/{uuid.uuid4()}", json={"name": "x"}, headers=auth_headers)
    assert r.status_code == 404


# --- delete ------------------------------------------------------------------------


def test_delete_cascades_turbines(client, db, auth_headers, site):
    assert client.delete(_url(site), headers=auth_headers).status_code == 204
    assert client.get(_url(site), headers=auth_headers).status_code == 404
    assert client.delete(_url(site), headers=auth_headers).status_code == 404
    n = db.scalar(
        select(func.count()).select_from(Turbine).where(Turbine.site_id == uuid.UUID(site["id"]))
    )
    assert n == 0


# --- turbines ----------------------------------------------------------------------


def test_list_turbines(client, auth_headers, site):
    r = client.get(_url(site, "/turbines"), headers=auth_headers)
    assert r.status_code == 200 and r.json() == site["turbines"]


def test_drag_sets_manual_and_outside(client, auth_headers, site):
    near = _drag(client, auth_headers, site, "T01", d_lat=0.001)
    assert near["id"] == "T01" and near["manual"] is True and near["outside"] is False
    far = _drag(client, auth_headers, site, "T02", d_lat=0.05)  # ~5.5 km north
    assert far["manual"] is True and far["outside"] is True
    stored = client.get(_url(site, "/turbines"), headers=auth_headers).json()
    assert stored[1] == far


def test_drag_unknown_turbine(client, auth_headers, site):
    r = client.patch(
        _url(site, "/turbines/T99"), json={"lat": 21.5, "lon": 91.9}, headers=auth_headers
    )
    assert r.status_code == 404 and _err(r)["code"] == "TURBINE_NOT_FOUND"


def test_drag_validation(client, auth_headers, site):
    r = client.patch(
        _url(site, "/turbines/T01"), json={"lat": 95, "lon": 91.9}, headers=auth_headers
    )
    assert _fields(r) == ["lat"]


def test_regenerate_keep_manual(client, auth_headers, site):
    moved = _drag(client, auth_headers, site)
    r = client.post(_url(site, "/layout/generate"), json={"keepManual": True}, headers=auth_headers)
    assert r.status_code == 200
    t03 = next(t for t in r.json()["turbines"] if t["id"] == "T03")
    assert t03 == moved

    r = client.post(_url(site, "/layout/generate"), headers=auth_headers)  # no body = Regenerate
    assert r.status_code == 200
    assert r.json()["turbines"] == site["turbines"]


def test_put_turbines_replaces_list(client, auth_headers, site):
    body = [
        {"id": "T10", "lat": 21.5, "lon": 91.9, "manual": True},
        {"id": "T02", "lat": 21.6, "lon": 91.9},  # ~11 km north: outside
    ]
    r = client.put(_url(site, "/turbines"), json=body, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json() == [
        {"id": "T02", "lat": 21.6, "lon": 91.9, "manual": False, "outside": True},
        {"id": "T10", "lat": 21.5, "lon": 91.9, "manual": True, "outside": False},
    ]
    s = client.get(_url(site), headers=auth_headers).json()
    assert s["count"] == 12 and s["layoutInfo"]["placed"] == 2


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (
            [{"id": "T01", "lat": 21.5, "lon": 91.9}, {"id": "T01", "lat": 21.5, "lon": 91.9}],
            "1.id",
        ),
        ([{"id": "X1", "lat": 21.5, "lon": 91.9}], "0.id"),
        ([{"id": "T1", "lat": 21.5, "lon": 91.9}], "0.id"),
        ([{"id": "T01", "lat": 21.5}], "0.lon"),
    ],
)
def test_put_turbines_validation(client, auth_headers, site, body, field):
    assert _fields(client.put(_url(site, "/turbines"), json=body, headers=auth_headers)) == [field]


def test_put_turbines_max_80(client, auth_headers, site):
    body = [{"id": f"T{k:02d}", "lat": 21.5, "lon": 91.9} for k in range(1, 82)]
    r = client.put(_url(site, "/turbines"), json=body, headers=auth_headers)
    assert r.status_code == 422


# --- seed CLI ----------------------------------------------------------------------


def test_seed_sites_without_admin(db):
    lines: list[str] = []
    assert cli.seed_sites(out=lines.append) == 1
    assert "create-admin" in lines[0]


def test_seed_sites_creates_all_bd_sites_idempotently(db, admin_user):
    lines: list[str] = []
    assert cli.seed_sites(out=lines.append) == 0
    assert lines[-1] == "Seed complete: 10 created, 0 already existed (total 10 BD sites)."

    # Running a second time is a no-op.
    lines2: list[str] = []
    assert cli.seed_sites(out=lines2.append) == 0
    assert lines2[-1] == "Seed complete: 0 created, 10 already existed (total 10 BD sites)."

    sites = list(db.scalars(select(Site).order_by(Site.name)))
    assert len(sites) == 10

    by_name = {s.name: site_service.site_out(s) for s in sites}
    assert set(by_name) == set(site_service.BD_SITE_NAMES.values())

    cox = by_name["Cox's Bazar"]
    assert (cox.lat, cox.lon, cox.model, cox.radius, cox.count, cox.layout_dir) == (
        21.45,
        91.98,
        "g36",
        3000,
        30,
        231,
    )
    assert cox.warnings == []

    # Sirajganj (24.45 N) is north of the 23.0 N study region boundary -> warning only.
    siraj = by_name["Sirajganj"]
    assert [w.code for w in siraj.warnings] == ["OUTSIDE_STUDY_REGION"]

    for out in by_name.values():
        assert out.model == "g36"
        assert out.radius == 3000
        assert out.layout_info.placed == out.count

    # Deleting one site and re-running seed-sites recreates only the missing one.
    db.delete(next(s for s in sites if s.name == "Teknaf"))
    db.commit()
    lines3: list[str] = []
    assert cli.seed_sites(out=lines3.append) == 0
    assert lines3[-1] == "Seed complete: 1 created, 9 already existed (total 10 BD sites)."
    assert db.scalar(select(func.count()).select_from(Site)) == 10
