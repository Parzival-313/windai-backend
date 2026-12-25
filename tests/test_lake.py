"""Delta lakehouse: build a fixture lake with the real builder, then read, rank, time-travel."""

import json
import uuid

import pytest

from app.core.config import get_settings
from app.core.errors import FieldValidationError, LakeUnavailableError, QueryNotAllowedError
from app.lake import service

pytest.importorskip("deltalake")
pytest.importorskip("duckdb")


@pytest.fixture(scope="module")
def lake_dir(tmp_path_factory):
    from app.lake.builder import build_lake, verify_lake

    out = tmp_path_factory.mktemp("lake")
    build_lake(out)
    verify_lake(out)
    return out


@pytest.fixture
def lake(lake_dir, monkeypatch):
    monkeypatch.setenv("LAKE_PATH", str(lake_dir))
    get_settings.cache_clear()
    yield lake_dir
    monkeypatch.undo()
    get_settings.cache_clear()


def test_manifest_and_tables(lake):
    manifest = json.loads((lake / "MANIFEST.json").read_text())
    assert manifest["tables"]["reference_sites"]["rows"] == 40
    names = {t["name"] for t in service.list_tables()["tables"]}
    assert names == {"reference_sites", "site_quarterly_wind"}


def test_time_travel_history_and_compare(lake):
    hist = service.table_history("reference_sites")["history"]
    assert [h["version"] for h in hist] == [0, 1]
    cmp = service.compare_versions("reference_sites", 0, 1)
    assert cmp["rows_from"] == 30 and cmp["rows_to"] == 40
    assert cmp["added_count"] == 10 and cmp["removed_count"] == 0


def test_bd_rows_have_no_actuals(lake):
    out = service.query_readonly(
        "SELECT count(*) AS n FROM reference_sites WHERE state = 'BD' AND is_labelled"
    )
    assert out["rows"][0]["n"] == 0


def test_rank_orders_descending_and_rejects_unknown_metric(lake):
    rows = service.rank_sites(state="BD", limit=5)["results"]
    values = [r["value"] for r in rows]
    assert values == sorted(values, reverse=True)
    assert all(r["state"] == "BD" for r in rows)
    with pytest.raises(FieldValidationError):
        service.rank_sites(metric="1; DROP TABLE x")


def test_version_pinned_query_differs(lake):
    sql = "SELECT count(*) AS n FROM reference_sites"
    v0 = service.query_readonly(sql, versions={"reference_sites": 0})["rows"][0]["n"]
    v1 = service.query_readonly(sql)["rows"][0]["n"]
    assert (v0, v1) == (30, 40)


def test_climatology_unknown_code_is_typed_error(lake):
    assert service.site_climatology("cox_bazar")["code"] == "cox_bazar"
    with pytest.raises(LakeUnavailableError):
        service.site_climatology("nowhere_" + uuid.uuid4().hex[:6])


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE reference_sites",
        "SELECT 1; SELECT 2",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_parquet('x.parquet')",
        "COPY reference_sites TO '/tmp/x.csv'",
        "SET memory_limit='10GB'",
        "SELECT * FROM glob('/*')",
        "ATTACH '/tmp/x.db'",
        "PRAGMA database_list",
        "",
    ],
)
def test_sql_guard_rejects(lake, sql):
    with pytest.raises(QueryNotAllowedError):
        service.query_readonly(sql)


def test_sql_must_reference_a_lake_table(lake):
    with pytest.raises(QueryNotAllowedError):
        service.query_readonly("SELECT 1")


def test_row_cap(lake):
    out = service.query_readonly("SELECT * FROM reference_sites", limit=5)
    assert out["count"] == 5


def test_missing_lake_is_typed_error(tmp_path, monkeypatch):
    monkeypatch.setenv("LAKE_PATH", str(tmp_path / "nope"))
    get_settings.cache_clear()
    try:
        with pytest.raises(LakeUnavailableError):
            service.list_tables()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# --- REST ----------------------------------------------------------------------------------


def test_rest_requires_auth(client):
    assert client.get("/api/v1/analytics/tables").status_code == 401
    assert client.post("/api/v1/analytics/query", json={"sql": "SELECT 1"}).status_code == 401


def test_rest_routes(client, auth_headers, lake):
    h = auth_headers
    assert client.get("/api/v1/analytics/tables", headers=h).json()["count"] == 2
    r = client.get("/api/v1/analytics/tables/reference_sites/compare?from=0&to=1", headers=h)
    assert r.json()["added_count"] == 10
    r = client.get("/api/v1/analytics/rank?state=BD&limit=2", headers=h)
    assert r.json()["results"][0]["code"] == "hatiya_island"
    r = client.post(
        "/api/v1/analytics/query",
        json={"sql": "SELECT count(*) AS n FROM reference_sites"},
        headers=h,
    )
    assert r.json()["rows"][0]["n"] == 40


def test_rest_guard_and_missing_lake_have_typed_codes(
    client, auth_headers, lake, tmp_path, monkeypatch
):
    r = client.post(
        "/api/v1/analytics/query", json={"sql": "DROP TABLE reference_sites"}, headers=auth_headers
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "QUERY_NOT_ALLOWED"
    monkeypatch.setenv("LAKE_PATH", str(tmp_path / "gone"))
    get_settings.cache_clear()
    r = client.get("/api/v1/analytics/tables", headers=auth_headers)
    assert r.status_code == 503 and r.json()["error"]["code"] == "LAKE_UNAVAILABLE"


def test_health_components_never_fails(client):
    r = client.get("/health/components")
    assert r.status_code == 200
    assert set(r.json()) == {"graph", "lake"}
    assert r.json()["graph"] in {"ok", "down", "not_configured"}
