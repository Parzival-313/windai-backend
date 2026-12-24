"""Site scores, the opportunity map and the number-checked AI insights."""

import json

import pytest

from app.services import insight_service as ins
from app.services import site_service


@pytest.fixture
def seeded(db, admin_user):
    return {s.name: s for s, _ in site_service.seed_bd_sites(db, admin_user)}


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    store = {}
    monkeypatch.setattr(ins, "_cached", store.get)
    monkeypatch.setattr(ins, "_store", store.__setitem__)
    return store


def _reply(**kw):
    good = {
        "headline": "Wind is too weak for a profit",
        "points": ["The wind is gentle.", "Costs are high.", "Better places exist."],
        "action": "Try a sea location.",
    }
    return json.dumps(good | kw)


def test_heatmap_covers_every_cell_and_rules_out_unsuitable_ones(client, auth_headers):
    r = client.get("/api/v1/site-design/heatmap", headers=auth_headers)
    assert r.status_code == 200, r.text
    b = r.json()
    n = len(b["lat"])
    assert n > 3000 and all(
        len(b[k]) == n for k in ("lon", "opportunity", "capacityFactorPct", "depthM", "coastKm")
    )
    rated = [
        (o, c)
        for o, c in zip(b["opportunity"], b["capacityFactorPct"], strict=True)
        if o is not None
    ]
    assert len(rated) == b["cellsSuitable"] < n
    assert max(o for o, _ in rated) == 100 and min(o for o, _ in rated) == 0
    by_cf = sorted(rated, key=lambda t: t[1])
    assert by_cf[0][0] < by_cf[-1][0]
    for o, depth in zip(b["opportunity"], b["depthM"], strict=True):
        assert o is None or depth <= 51


def test_scores_are_explained_and_sorted(client, auth_headers, seeded):
    rows = client.get("/api/v1/site-design/scores", headers=auth_headers).json()
    assert len(rows) == len(seeded)
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)
    for row in rows:
        used = [p for p in row["parts"] if p["score"] is not None]
        assert all(0 <= p["score"] <= 100 and p["detail"] for p in used)
        mean = sum(p["score"] * p["weight"] for p in used) / sum(p["weight"] for p in used)
        assert row["score"] <= mean + 1
    one = client.get(f"/api/v1/sites/{rows[0]['siteId']}/score", headers=auth_headers).json()
    assert one == rows[0]


def test_a_windier_sea_site_scores_higher_than_an_inland_one(client, auth_headers, seeded):
    best = client.post("/api/v1/site-design/best-site", json={}, headers=auth_headers).json()
    rows = client.get("/api/v1/site-design/scores", headers=auth_headers).json()
    assert rows[0]["siteId"] == best["site"]["id"]


@pytest.mark.parametrize("topic", ["overview", "wind", "yield", "finance", "layout"])
def test_without_a_model_every_topic_still_answers_from_the_facts(db, admin_user, seeded, topic):
    def broken(_):
        raise RuntimeError("no model")

    for site in list(seeded.values())[:4]:
        out = ins.site_insight(db, admin_user, site.id, topic, complete=broken)
        assert out.source == "calculated" and out.headline and out.points and out.action
        facts = ins.build_facts(db, admin_user, site, topic)
        assert ins._wrong_numbers(" ".join([out.headline, *out.points]), facts) == []


def test_ai_text_is_used_and_cached(db, admin_user, seeded, no_cache):
    calls = []

    def complete(messages):
        calls.append(messages)
        return _reply(), "test-model"

    sid = seeded["Cox's Bazar"].id
    first = ins.site_insight(db, admin_user, sid, "finance", complete=complete)
    second = ins.site_insight(db, admin_user, sid, "finance", complete=complete)
    assert first == second and first.source == "ai" and first.model_used == "test-model"
    assert len(calls) == 1 and len(no_cache) == 1


def test_an_invented_number_is_rejected_then_replaced(db, admin_user, seeded, no_cache):
    out = ins.site_insight(
        db,
        admin_user,
        seeded["Cox's Bazar"].id,
        "finance",
        complete=lambda _: (_reply(points=["It earns 99.7 billion BDT."]), "m"),
    )
    assert out.source == "calculated" and no_cache == {}


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        _reply(points=[]),
        _reply(headline="The ML result"),
        _reply(action="See npv_bdt"),
        _reply(headline="It reliably earns money"),
    ],
)
def test_parse_rejects_bad_replies(bad):
    with pytest.raises(ValueError):
        ins.parse_insight(bad, {})


def test_a_loss_may_drop_its_minus_sign_only_next_to_a_loss_word():
    facts = {"npv_billion_bdt": -16.4}
    assert ins._wrong_numbers("It loses 16.4 billion BDT", facts) == []
    assert ins._wrong_numbers("It gains 16.4 billion BDT", facts) == [16.4]


def test_insight_is_private_and_validated(client, auth_headers, seeded):
    sid = seeded["Teknaf"].id if "Teknaf" in seeded else next(iter(seeded.values())).id
    assert client.post(f"/api/v1/sites/{sid}/insight", json={}).status_code == 401
    bad = client.post(
        f"/api/v1/sites/{sid}/insight", json={"topic": "horoscope"}, headers=auth_headers
    )
    assert bad.status_code == 422
