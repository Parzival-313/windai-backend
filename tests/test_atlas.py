"""The saved sea atlas: public, complete, and in step with the live search."""

from app.services import insight_service, study_grid


def test_atlas_is_public_and_covers_every_cell(client):
    r = client.get("/api/v1/site-design/atlas")
    assert r.status_code == 200, r.text
    assert r.headers["content-encoding"] == "gzip"
    b = r.json()
    n = len(study_grid.load())
    for key in ("lat", "lon", "zone", "block", "node", "cf_pct", "mean_ms", "depth_m", "coast_km"):
        assert len(b[key]) == n, key
    assert len(b["month_ms"]) == 12 and all(len(m) == n for m in b["month_ms"])
    assert sum(z["cells"] for z in b["zones"]) == n
    nodes = max(b["node"]) + 1
    assert len(b["partner_pct"]) == len(b["calm_pct"]) == nodes
    for i, row in enumerate(b["partner_pct"]):
        assert len(row) == nodes and all(0 <= v <= 100 for v in row)
        assert row[i] == 0  # a place never works while it is calm itself


def test_atlas_agrees_with_the_live_opportunity_map(client, db):
    b = client.get("/api/v1/site-design/atlas").json()
    cf, ok = insight_service._cells(db)
    assert [v == 0 for v in b["block"]] == ok.tolist()
    assert max(abs(x - y * 100) for x, y in zip(b["cf_pct"], cf, strict=True)) < 0.06


def test_build_order_uses_only_open_places_with_a_gap_between_them(client):
    b = client.get("/api/v1/site-design/atlas").json()
    order = b["order"]
    assert len(order) == len(set(order)) == 100
    assert all(b["block"][i] == 0 for i in order)
    for a, i in enumerate(order):
        near = study_grid.distance_km(b["lat"][i], b["lon"][i])[order[a + 1 :]]
        assert not len(near) or near.min() >= 9


def test_atlas_without_gzip(client):
    r = client.get("/api/v1/site-design/atlas", headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200 and "content-encoding" not in r.headers
    assert r.json()["block_mw"] == 100
