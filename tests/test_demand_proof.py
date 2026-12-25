"""Wind and moved use together: the saved year, operator limits, false data, signatures, export."""

import json
from dataclasses import replace
from datetime import date

import numpy as np
import pytest

from app.physics import flex
from app.services import demand_proof as p
from app.services import demand_service as d

WINDY = date(2026, 9, 23)
BASE = "/api/v1/demand"


@pytest.fixture(scope="module")
def year():
    return p.compute()


def test_the_saved_year_can_be_repeated_exactly(year):
    assert json.loads(json.dumps(year)) == p.saved()


def test_the_published_result_is_a_fair_comparison(year):
    m = year["methods"]
    assert year["plansChecked"] == year["days"] == 335
    assert m["both"]["outageAvoidedGwh"] > m["rule"]["outageAvoidedGwh"]
    assert m["both"]["outageAvoidedGwh"] > m["wind"]["outageAvoidedGwh"]
    assert m["both"]["worsePeakDays"] < 0.1 * m["rule"]["worsePeakDays"]
    low, high = year["range"]["outageAvoidedPct"]
    assert low < m["both"]["outageAvoidedPct"] < high
    # fewer people taking part must never look better
    assert m["quarter"]["valueBdt"] < m["half"]["valueBdt"] < m["both"]["valueBdt"]


def test_payback_and_scale_arithmetic(year):
    e, a = year["economics"], d.assumptions()
    left = e["windValueBdtPerYear"] - e["windRunBdtPerYear"]
    assert e["windPaybackYears"] == pytest.approx(e["windBuildBdt"] / left, abs=0.06)
    left = e["moveExtraValueBdtPerYear"] - e["moveRunBdtPerYear"]
    assert e["movePaybackYears"] == pytest.approx(e["moveSetupBdt"] / left, abs=0.06)
    income = e["usd100mManagedMw"] * 1000 * e["feeBdtPerKwYear"]
    assert income / a["programme"]["bdtPerUsd"]["value"] == pytest.approx(100e6, rel=0.01)
    assert sum(e["usd100mMix"].values()) == pytest.approx(100e6, rel=0.01)
    assert e["usd100mMix"]["managed"] == 0  # the business plan counts on wind checks only
    own = a["business"]["teamBdtPerYear"] + e["breakEvenMw"] * 1000 * e["ownCostBdtPerKwYear"]
    assert e["breakEvenMw"] * 1000 * e["feeBdtPerKwYear"] == pytest.approx(own, rel=0.02)


def test_the_plan_sees_the_forecast_and_not_the_real_wind():
    x = d.saved_day(WINDY)
    blind = replace(x, sea_real=np.zeros(24))
    assert d.build_plan(x, {}, 1000)["change"] == d.build_plan(blind, {}, 1000)["change"]


def test_sea_wind_file_is_complete_and_in_range():
    for day, (real, ahead) in d.sea_wind().items():
        assert len(real) == len(ahead) == 24, day
        assert min(real.min(), ahead.min()) >= 0 and max(real.max(), ahead.max()) <= d.sea_share()


# --- the control room ---------------------------------------------------------------------


def test_stop_moves_exactly_nothing():
    plan = d.replay(WINDY, {}, 1000, d.Limits(max_added_mw=0))
    assert set(plan["change"]) == {0}
    assert all(x["usual"] == x["planned"] for x in plan["loads"])


def test_closed_hours_get_no_extra_load_on_any_day():
    closed = (0, 1, 2, 23)
    for name in d.days()["days"][::20]:
        plan = d.replay(date.fromisoformat(name), {}, 1000, d.Limits(blocked_hours=closed))
        assert max(plan["change"][h] for h in closed) <= 1, name
        assert d.BLOCKED_CHECK in plan["checks"]


def test_a_load_with_too_few_free_hours_keeps_its_usual_hours():
    plan = d.replay(WINDY, {}, 0, d.Limits(blocked_hours=tuple(range(24))))
    assert set(plan["change"]) == {0} and plan["held"]


def test_the_limit_can_only_be_lowered():
    assert d.Limits(max_added_mw=5000).kwargs()["max_added_mw"] == 900


def test_plan_holds_if_the_new_wind_stops():
    load = flex.FlexLoad("x", np.full(24, 200.0), np.ones(24, bool), 1200)
    calm = np.full(24, 10000.0)
    calm[12] = 11000
    windy = calm - np.where(np.arange(24) == 12, 6000.0, 0)  # the wind hides the calm-day peak
    plain = flex.optimise(windy, [load], max_added_mw=5000)
    safe = flex.optimise(windy, [load], max_added_mw=5000, without_wind=calm)
    assert (calm + plain.change).max() > calm.max() + 1
    assert (calm + safe.change).max() <= calm.max() + flex.TOLERANCE_MW and safe.problems == []


# --- false data and changed plans -------------------------------------------------------------


def test_data_check_notices_false_readings_but_trusts_a_normal_day():
    x = d.saved_day(WINDY)
    assert d.data_check(x)["ok"]
    assert not d.data_check(p._altered(x, 19, 1.4))["ok"]
    assert not d.data_check(p._altered(x, slice(None), 0.7))["ok"]
    assert not d.data_check(replace(x, before_expected=None))["ok"]


def test_every_drill_is_stopped(client):
    r = client.get(BASE + "/drills")
    assert r.status_code == 200
    out = r.json()
    assert out["passed"] == len(out["drills"]) == 9, [x for x in out["drills"] if not x["ok"]]


def test_signature_survives_a_browser_and_shows_a_change(client):
    plan = client.post(BASE + "/plan", json={"day": WINDY.isoformat(), "windMw": 1000}).json()
    # a browser writes 1.0 as 1
    plan["savings"] = {
        k: int(v) if isinstance(v, float) and v.is_integer() else v
        for k, v in plan["savings"].items()
    }
    assert client.post(BASE + "/plan/verify", json=plan).json() == {"genuine": True}
    plan["change"][4] += 1
    assert client.post(BASE + "/plan/verify", json=plan).json() == {"genuine": False}
    for bad in ({}, {"signature": 5}, {"signature": "é"}, plan | {"signature": "0" * 64}):
        assert client.post(BASE + "/plan/verify", json=bad).json() == {"genuine": False}


# --- for other systems --------------------------------------------------------------------------


def test_export_holds_the_same_numbers(client):
    body = {"day": WINDY.isoformat(), "windMw": 500, "maxAddedMw": 400}
    plan = client.post(BASE + "/plan", json=body).json()
    event = client.post(BASE + "/plan/event", json=body).json()
    assert [i["payloads"][0]["values"][0] for i in event["intervals"]] == [
        1000 * v for v in plan["change"]
    ]
    assert plan["planId"] in event["eventName"]
    r = client.post(BASE + "/plan/csv", json=body)
    assert r.headers["content-type"].startswith("text/csv")
    rows = [line.split(",") for line in r.text.strip().splitlines()[2:]]
    assert [int(row[2]) for row in rows] == plan["change"]


def test_year_with_wind_is_public(client):
    assert client.get(BASE + "/wind-backtest").json() == p.saved()


@pytest.mark.parametrize("extra", [{"blockedHours": [24]}, {"maxAddedMw": -1}, {"maxAddedMw": 901}])
def test_bad_operator_limits_are_refused(client, extra):
    assert client.post(BASE + "/plan", json={"day": "2026-09-23", **extra}).status_code == 422


def test_a_day_without_wind_data_says_so(client):
    r = client.post(BASE + "/plan", json={"day": "2026-12-23", "windMw": 100})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "WIND_NOT_FOUND")


def test_the_picture_of_the_year_agrees_with_the_test_year():
    p, alone = d.year_picture(), d.default_backtest()
    days = [v for v in p["cutGwh"] if v is not None]
    assert len(days) == alone["days"] and sum(v > 0 for v in days) == alone["cutDays"]
    assert sum(days) == pytest.approx(alone["methods"]["plan"]["outageGwh"], rel=0.01)
    assert sum(p["perThousand"].values()) == pytest.approx(1000, abs=0.1)
    assert max(p["monthPeakMw"]) < d.facts()["recordMw"]


def test_the_page_can_show_both_cases_of_spare_oil_and_a_plan_made_in_the_evening():
    w = p.saved()
    strict, m = w["noSpareOilGwh"], w["methods"]
    assert strict["wind"] == m["wind"]["outageAvoidedGwh"]  # wind moves nothing
    assert strict["both"] < strict["careful"] < strict["wind"] and strict["move"] < 0
    assert w["madeAtEight"]["missPctAtMidnight"] < w["madeAtEight"]["missPct"] < 5
    assert abs(m["early"]["peakCutMw"] - m["both"]["peakCutMw"]) < 20


def test_a_plan_on_strange_data_is_not_given_out_until_a_person_looked(client):
    day = next(x.day for x in p._usable() if not d.data_check(x)["ok"]).isoformat()
    ask = {"day": day}
    plan = client.post("/api/v1/demand/plan", json=ask).json()
    assert plan["needsPerson"] and plan["signature"] is None
    for path in ("csv", "event"):
        r = client.post(f"/api/v1/demand/plan/{path}", json=ask)
        assert r.status_code == 409 and r.json()["error"]["code"] == "DATA_NOT_CHECKED"
    ask["dataChecked"] = True
    assert client.post("/api/v1/demand/plan", json=ask).json()["signature"]
    assert client.post("/api/v1/demand/plan/event", json=ask).status_code == 200
