"""PB4 tests: GET /api/v1/sites/{site_id}/forecast with mocked Open-Meteo and Redis."""

import inspect
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import redis

from app.models.user import User
from app.physics import power
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import advisor_service, forecast_service, site_service, turbine_service

SITES_BASE = "/api/v1/sites"


class FakeRedis:
    """In-memory Redis stand-in for offline forecast cache tests."""

    def __init__(self, *, fail_get: bool = False, fail_set: bool = False) -> None:
        self.store: dict[str, tuple[str, int | None]] = {}
        self.fail_get = fail_get
        self.fail_set = fail_set

    def get(self, key: str) -> str | None:
        if self.fail_get:
            raise redis.ConnectionError("redis down on get")
        entry = self.store.get(key)
        return entry[0] if entry is not None else None

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        if self.fail_set:
            raise redis.ConnectionError("redis down on set")
        self.store[key] = (value, ex)
        return True

    def close(self) -> None:
        return None


def _open_meteo_payload(
    *,
    wind_height_m: int,
    hours: int,
    speeds: list[float] | None = None,
) -> dict:
    base = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)
    times = [(base + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]
    default_speeds = [2.0, 5.5, 11.5, 26.0]
    ws = (
        speeds
        if speeds is not None
        else [default_speeds[i % len(default_speeds)] for i in range(hours)]
    )
    dirs = [float((120 + i * 15) % 360) for i in range(hours)]
    return {
        "latitude": 21.45,
        "longitude": 91.98,
        "hourly": {
            "time": times,
            f"wind_speed_{wind_height_m}m": ws,
            f"wind_direction_{wind_height_m}m": dirs,
        },
    }


def _create_site(
    client,
    auth_headers,
    *,
    name: str = "Forecast Test Site",
    model: str = "g36",
    count: int = 4,
) -> dict:
    r = client.post(
        SITES_BASE,
        json={
            "name": name,
            "lat": 21.45,
            "lon": 91.98,
            "radius": 2500,
            "count": count,
            "model": model,
            "layoutDir": 210,
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_forecast_24_48_72_hours_matches_power_curve_and_height_metadata(
    client, db, auth_headers, monkeypatch
):
    fake_redis = FakeRedis()
    monkeypatch.setattr(forecast_service, "_get_redis_client", lambda: fake_redis)

    recorded_calls: list[dict] = []

    def fake_get(url: str, *, params: dict, timeout: float):
        recorded_calls.append({"url": url, "params": dict(params), "timeout": timeout})
        hourly_param = params["hourly"]
        height_m = int(hourly_param.split(",")[0].split("_")[-1].removesuffix("m"))
        hours = int(params["forecast_hours"])
        payload = _open_meteo_payload(wind_height_m=height_m, hours=hours)
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    monkeypatch.setattr(forecast_service.httpx, "get", fake_get)

    site_g36 = _create_site(client, auth_headers, name="G36 Site", model="g36", count=4)
    cls_g36 = turbine_service.get_class(db, "g36")
    n_turbines = len(site_g36["turbines"])
    assert n_turbines == 4

    for req_hours, query_suffix in [(24, ""), (48, "?hours=48"), (72, "?hours=72")]:
        resp = client.get(
            f"{SITES_BASE}/{site_g36['id']}/forecast{query_suffix}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()

        assert data["site_id"] == site_g36["id"]
        assert data["forecast_hours"] == req_hours
        assert data["wind_height_m"] == 80
        assert data["hub_height_m"] == 90
        assert data["height_difference_m"] == -10.0
        assert data["turbine_class_id"] == "g36"
        assert data["n_turbines"] == n_turbines
        assert data["rated_capacity_kw"] == float(n_turbines * cls_g36.rated_kw)
        assert data["stale"] is False
        assert data["disclaimer"] == DEMO_DISCLAIMER
        assert "Open-Meteo" in data["forecast_source"]
        assert any("no vertical shear scaling applied" in note for note in data["assumptions"])
        assert any("80 m" in note and "90 m" in note for note in data["assumptions"])

        series = data["series"]
        assert len(series) == req_hours

        # Verify below cut-in (2.0), cubic ramp (5.5), rated (11.5), and above cut-out (26.0)
        expected_total = 0.0
        for item in series:
            expected_kw = round(power.power_kw(cls_g36, item["wind_speed_ms"]) * n_turbines, 3)
            assert item["estimated_power_kw"] == expected_kw
            assert item["interval_energy_kwh"] == expected_kw
            expected_total += expected_kw

        expected_total = round(expected_total, 3)
        assert data["total_estimated_energy_kwh"] == expected_total
        expected_cf = round(
            expected_total / (data["rated_capacity_kw"] * req_hours),
            6,
        )
        assert data["estimated_capacity_factor"] == expected_cf

    assert len(recorded_calls) == 3
    for call in recorded_calls:
        assert call["timeout"] == 5.0
        assert call["params"]["wind_speed_unit"] == "ms"
        assert call["params"]["timezone"] == "GMT"
        assert call["params"]["hourly"] == "wind_speed_80m,wind_direction_80m"

    # Also verify g45 (105m -> 120m, +15m) and g62 (125m -> 120m, -5m)
    site_g45 = _create_site(client, auth_headers, name="G45 Site", model="g45", count=2)
    r_g45 = client.get(f"{SITES_BASE}/{site_g45['id']}/forecast", headers=auth_headers)
    assert r_g45.status_code == 200
    assert r_g45.json()["wind_height_m"] == 120
    assert r_g45.json()["hub_height_m"] == 105
    assert r_g45.json()["height_difference_m"] == 15.0

    site_g62 = _create_site(client, auth_headers, name="G62 Site", model="g62", count=2)
    r_g62 = client.get(f"{SITES_BASE}/{site_g62['id']}/forecast", headers=auth_headers)
    assert r_g62.status_code == 200
    assert r_g62.json()["wind_height_m"] == 120
    assert r_g62.json()["hub_height_m"] == 125
    assert r_g62.json()["height_difference_m"] == -5.0


def test_forecast_invalid_hours_returns_422(client, auth_headers):
    site = _create_site(client, auth_headers)
    for bad in ("12", "96", "abc"):
        r = client.get(f"{SITES_BASE}/{site['id']}/forecast?hours={bad}", headers=auth_headers)
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_forecast_requires_auth_and_owner_scoping(client, db, auth_headers):
    r_unauth = client.get(f"{SITES_BASE}/{uuid.uuid4()}/forecast")
    assert r_unauth.status_code == 401
    assert r_unauth.json()["error"]["code"] == "NOT_AUTHENTICATED"

    r_missing = client.get(f"{SITES_BASE}/{uuid.uuid4()}/forecast", headers=auth_headers)
    assert r_missing.status_code == 404
    assert r_missing.json()["error"]["code"] == "SITE_NOT_FOUND"

    other = User(email="other-forecast@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.45, lon=91.98))

    r_other = client.get(f"{SITES_BASE}/{theirs.id}/forecast", headers=auth_headers)
    assert r_other.status_code == 404
    assert r_other.json()["error"]["code"] == "SITE_NOT_FOUND"


def test_forecast_missing_coordinates_returns_actionable_422(
    client, db, auth_headers, monkeypatch
):
    site = _create_site(client, auth_headers)
    orm_site = db.get(site_service.Site, uuid.UUID(site["id"]))
    assert orm_site is not None

    fake_site = SimpleNamespace(
        id=orm_site.id,
        center=None,
        turbine_class_id=orm_site.turbine_class_id,
        turbines=orm_site.turbines,
    )
    monkeypatch.setattr(site_service, "get_site", lambda _db, _owner, _id: fake_site)

    r = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "FORECAST_MISSING_COORDINATES"
    assert "coordinates" in r.json()["error"]["message"].lower()


def test_forecast_missing_or_invalid_power_curve_returns_actionable_422(
    client, db, auth_headers, monkeypatch
):
    site = _create_site(client, auth_headers)
    orm_site = db.get(site_service.Site, uuid.UUID(site["id"]))
    assert orm_site is not None

    fake_site = SimpleNamespace(
        id=orm_site.id,
        center=orm_site.center,
        turbine_class_id="unknown-curve",
        turbines=orm_site.turbines,
    )
    monkeypatch.setattr(site_service, "get_site", lambda _db, _owner, _id: fake_site)

    r = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "FORECAST_MISSING_POWER_CURVE"
    assert "power curve" in r.json()["error"]["message"].lower()


def test_forecast_fresh_cache_hit_skips_provider(client, auth_headers, monkeypatch):
    fake_redis = FakeRedis()
    monkeypatch.setattr(forecast_service, "_get_redis_client", lambda: fake_redis)

    clock = {"epoch": 1_700_000_000.0}
    fixed_now = datetime(2026, 12, 15, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(forecast_service, "_now_epoch", lambda: clock["epoch"])
    monkeypatch.setattr(forecast_service, "_now_utc", lambda: fixed_now)

    calls = {"count": 0}

    def fake_get(url: str, *, params: dict, timeout: float):
        calls["count"] += 1
        return httpx.Response(
            200,
            json=_open_meteo_payload(wind_height_m=80, hours=24),
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(forecast_service.httpx, "get", fake_get)

    site = _create_site(client, auth_headers)
    r1 = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r1.status_code == 200
    assert r1.json()["stale"] is False
    assert calls["count"] == 1

    # Advance 5 minutes (still inside 30-minute default cache TTL)
    clock["epoch"] += 300.0
    r2 = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r2.status_code == 200
    assert r2.json()["stale"] is False
    assert r2.json()["generated_at"] == r1.json()["generated_at"]
    assert calls["count"] == 1


def test_forecast_provider_failure_serves_stale_cache_with_flag_and_timestamp(
    client, auth_headers, monkeypatch
):
    fake_redis = FakeRedis()
    monkeypatch.setattr(forecast_service, "_get_redis_client", lambda: fake_redis)

    clock = {"epoch": 1_700_000_000.0}
    original_ts = datetime(2026, 12, 15, 3, 30, tzinfo=UTC)
    monkeypatch.setattr(forecast_service, "_now_epoch", lambda: clock["epoch"])
    monkeypatch.setattr(forecast_service, "_now_utc", lambda: original_ts)

    state = {"fail": False}

    def fake_get(url: str, *, params: dict, timeout: float):
        if state["fail"]:
            raise httpx.TimeoutException("open-meteo timed out")
        return httpx.Response(
            200,
            json=_open_meteo_payload(wind_height_m=80, hours=24),
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(forecast_service.httpx, "get", fake_get)

    site = _create_site(client, auth_headers)
    r_live = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r_live.status_code == 200
    assert r_live.json()["stale"] is False
    live_generated_at = r_live.json()["generated_at"]

    # Expire fresh cache TTL, then fail Open-Meteo -> must serve stale cache with original ts
    clock["epoch"] += 3600.0
    state["fail"] = True
    r_stale = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r_stale.status_code == 200
    stale_data = r_stale.json()
    assert stale_data["stale"] is True
    assert stale_data["generated_at"] == live_generated_at
    assert stale_data["series"] == r_live.json()["series"]
    assert any("stale cached forecast" in note.lower() for note in stale_data["assumptions"])


def test_forecast_provider_failure_without_cache_returns_503(
    client, auth_headers, monkeypatch
):
    fake_redis = FakeRedis()
    monkeypatch.setattr(forecast_service, "_get_redis_client", lambda: fake_redis)

    def failing_get(url: str, *, params: dict, timeout: float):
        raise httpx.TimeoutException("provider timeout")

    monkeypatch.setattr(forecast_service.httpx, "get", failing_get)

    site = _create_site(client, auth_headers)
    r = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "FORECAST_UNAVAILABLE"


def test_forecast_redis_down_falls_back_to_live_provider_cleanly(
    client, auth_headers, monkeypatch
):
    broken_redis = FakeRedis(fail_get=True, fail_set=True)
    monkeypatch.setattr(forecast_service, "_get_redis_client", lambda: broken_redis)

    def fake_get(url: str, *, params: dict, timeout: float):
        return httpx.Response(
            200,
            json=_open_meteo_payload(wind_height_m=80, hours=24),
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(forecast_service.httpx, "get", fake_get)

    site = _create_site(client, auth_headers)
    r = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["stale"] is False
    assert len(r.json()["series"]) == 24


def test_forecast_zero_turbines_returns_zero_energy_and_null_capacity_factor(
    client, auth_headers, monkeypatch
):
    fake_redis = FakeRedis()
    monkeypatch.setattr(forecast_service, "_get_redis_client", lambda: fake_redis)

    def fake_get(url: str, *, params: dict, timeout: float):
        return httpx.Response(
            200,
            json=_open_meteo_payload(wind_height_m=80, hours=24),
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(forecast_service.httpx, "get", fake_get)

    site = _create_site(client, auth_headers, count=3)
    cleared = client.put(f"{SITES_BASE}/{site['id']}/turbines", json=[], headers=auth_headers)
    assert cleared.status_code == 200

    r = client.get(f"{SITES_BASE}/{site['id']}/forecast", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["n_turbines"] == 0
    assert data["rated_capacity_kw"] == 0.0
    assert data["total_estimated_energy_kwh"] == 0.0
    assert data["estimated_capacity_factor"] is None
    assert all(p["estimated_power_kw"] == 0.0 for p in data["series"])


def test_forecast_not_wired_into_advisor():
    source = inspect.getsource(advisor_service)
    assert "forecast_service" not in source
