"""Wind and moved use together: the saved year, operator limits, false data, signatures, export."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime

import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core import security
from app.models.user import User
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


def test_signature_survives_a_browser_and_shows_a_change(client, db):
    plan = client.post(BASE + "/plan", json={"day": WINDY.isoformat(), "windMw": 1000}).json()
    # a browser writes 1.0 as 1
    plan["savings"] = {
        k: int(v) if isinstance(v, float) and v.is_integer() else v
        for k, v in plan["savings"].items()
    }
    answer = {"genuine": True, "approved": False, "expired": True}  # a day of the past
    assert client.post(BASE + "/plan/verify", json=plan).json() == answer
    plan["change"][4] += 1
    assert client.post(BASE + "/plan/verify", json=plan).json()["genuine"] is False
    for bad in ({}, {"signature": 5}, {"signature": "é"}, plan | {"signature": "0" * 64}):
        assert client.post(BASE + "/plan/verify", json=bad).json()["genuine"] is False


# --- for other systems --------------------------------------------------------------------------


def test_export_holds_the_same_numbers(client, db):
    body = {"day": WINDY.isoformat(), "windMw": 500, "maxAddedMw": 400}
    plan = client.post(BASE + "/plan", json=body).json()
    event = client.post(BASE + "/plan/event", json=body).json()
    assert [i["payloads"][0]["values"][0] for i in event["intervals"]] == [
        1000 * v for v in plan["change"]
    ]
    assert plan["planId"] in event["eventName"] and event["eventName"].endswith("-NOT-APPROVED")
    assert event["aeolus"]["approved"] is False
    assert event["aeolus"]["validUntil"] == plan["validUntil"]
    r = client.post(BASE + "/plan/csv", json=body)
    assert r.headers["content-type"].startswith("text/csv")
    assert "Simulation, NOT approved" in r.text.splitlines()[0]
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


def test_one_false_hour_is_noticed_although_the_day_looks_normal():
    x = d.saved_day(WINDY)
    held = [d.data_check(p._altered(x, h, 1.15)) for h in range(24)]
    assert not any(c["ok"] for c in held)
    assert any("stands out" in c["why"] for c in held)
    assert held[12]["why"].startswith("12:00")
    caught = p.saved()["dataCheck"]
    assert caught["caughtPct"]["oneHour15"] >= 99 and caught["daysHeld"] < 25
    assert min(caught["caughtPct"][k] for k in ("wholeDay15", "wholeDayLow15")) > 95
    assert caught["caughtPct"]["twoHours15"] > 95  # two false hours no longer hide each other


def test_the_careful_plan_adds_nothing_where_power_was_cut_the_day_before():
    for name in d.days()["days"][::15]:
        x = d.saved_day(date.fromisoformat(name))
        plan = d.build_plan(x, {}, 0, d.Limits(careful=True))
        cut = x.before[:, d.SHED] > 0
        assert max([0, *np.array(plan["change"])[cut]]) <= 1, name
        assert d.CAREFUL_CHECK in plan["checks"] and plan["limits"]["careful"]


def test_the_careful_plan_costs_part_of_the_gain_and_the_page_can_say_how_much():
    y = p.saved()
    m, careful = y["methods"], y["carefulPlan"]
    assert m["wind"]["peakCutMw"] < m["careful"]["peakCutMw"] < m["both"]["peakCutMw"]
    assert careful["paybackYears"] > y["economics"]["movePaybackYears"]


def test_what_moving_use_is_worth_depends_on_spare_oil_when_a_cut_costs_more():
    price = p.saved()["cutPrice"]
    assert price["normal"]["paybackYears"] == {"70": None, "227": None}
    assert price["careful"]["paybackYears"]["227"] > 10 * price["spareOil"]["careful"]["227"]
    assert price["careful"]["noGainAboveBdt"] > 5 * price["normal"]["noGainAboveBdt"]


def test_our_count_of_undelivered_power_agrees_with_an_outside_study():
    check = p.saved()["outsideCheck"]
    assert check["oursGwh"] == pytest.approx(check["theirsGwh"], rel=0.005)


def test_the_ai_helps_on_the_days_it_expects_to_be_unusual():
    y = p.saved()["unusualDays"]
    assert y["days"] == 67 and y["missPct"] < y["yesterdayMissPct"] < y["weekMissPct"]
    assert y["peakCutMw"]["both"] > max(y["peakCutMw"]["week"], y["peakCutMw"]["timetable"])


def test_the_safety_tests_run_on_the_day_that_is_shown(client):
    out = client.get(BASE + "/drills", params={"day": WINDY.isoformat()}).json()
    assert out["day"] == WINDY.isoformat() and out["passed"] == 9
    assert client.get(BASE + "/drills", params={"day": "2026-12-23"}).status_code == 404
    assert client.get(BASE + "/drills", params={"day": "2020-01-01"}).status_code == 404


# --- who decides --------------------------------------------------------------------------------

SHOWN = {"day": WINDY.isoformat(), "windMw": 1000}


def _strange_day():
    return next(x.day for x in p._usable() if not d.data_check(x)["ok"]).isoformat()


def _decide(client, headers, decision, plan=None):
    body = {"decision": decision} | ({"plan": plan} if plan else {})
    return client.post(BASE + "/decisions", json=body, headers=headers)


def test_only_a_signed_in_operator_can_decide(client, db):
    assert _decide(client, {}, "approved", SHOWN).status_code == 401
    password = "another-good-pw1"
    db.add(User(email="user@example.com", password_hash=security.hash_password(password)))
    db.commit()
    r = client.post("/api/v1/auth/login", json={"email": "user@example.com", "password": password})
    headers = {"Authorization": f"Bearer {r.json()['accessToken']}"}
    assert _decide(client, headers, "stopped").json()["error"]["code"] == "ADMIN_ONLY"
    assert client.get(BASE + "/decisions").json()["total"] == 0


def test_strange_data_is_released_by_an_operator_and_not_by_a_visitor(client, auth_headers):
    ask = {"day": _strange_day()}
    plan = client.post(BASE + "/plan", json=ask).json()
    assert plan["needsPerson"] and plan["signature"] is None
    # what a visitor writes in the request does not count
    claimed = client.post(BASE + "/plan", json=ask | {"dataChecked": True}).json()
    assert claimed["needsPerson"] and claimed["signature"] is None
    for path in ("csv", "event"):
        r = client.post(f"{BASE}/plan/{path}", json=ask)
        assert r.status_code == 409 and r.json()["error"]["code"] == "DATA_NOT_CHECKED"
    assert _decide(client, auth_headers, "approved", ask).status_code == 409
    assert _decide(client, auth_headers, "data_checked", ask).status_code == 201
    assert client.post(BASE + "/plan", json=ask).json()["signature"]
    assert client.post(BASE + "/plan/event", json=ask).status_code == 200
    again = _decide(client, auth_headers, "data_checked", SHOWN)
    assert again.json()["error"]["code"] == "NOTHING_TO_CHECK"


def test_approval_counts_for_one_plan_until_it_is_rejected_or_all_is_stopped(client, auth_headers):
    plan = client.post(BASE + "/plan", json=SHOWN).json()

    def approved():
        return client.post(BASE + "/plan/verify", json=plan).json()["approved"]

    assert not approved()
    log = _decide(client, auth_headers, "approved", SHOWN).json()
    assert log["decisions"][0]["planId"] == plan["planId"] and approved()
    given = client.post(BASE + "/plan/event", json=SHOWN).json()
    assert given["aeolus"]["approved"] and "NOT" not in given["eventName"]
    _decide(client, auth_headers, "stopped")
    assert not approved()
    assert client.post(BASE + "/plan/csv", json=SHOWN).json()["error"]["code"] == "PLANS_STOPPED"
    assert _decide(client, auth_headers, "approved", SHOWN).status_code == 409
    _decide(client, auth_headers, "started")
    assert approved()
    _decide(client, auth_headers, "rejected", SHOWN)
    assert not approved()


def test_the_log_shows_no_name_and_notices_a_changed_row(client, db, auth_headers):
    for decision in ("stopped", "started", "stopped"):
        _decide(client, auth_headers, decision)
    log = client.get(BASE + "/decisions").json()
    assert (
        log["unchanged"] and log["stopped"] and [r["number"] for r in log["decisions"]] == [3, 2, 1]
    )
    assert "@" not in json.dumps(log)
    with pytest.raises(DBAPIError, match="only grow"):
        db.execute(text("UPDATE plan_decisions SET decision = 'started' WHERE number = 3"))
    db.rollback()
    with pytest.raises(DBAPIError, match="only grow"):
        db.execute(text("DELETE FROM plan_decisions WHERE number = 2"))
    db.rollback()
    # even someone who can switch the trigger off leaves a trace
    db.execute(text("ALTER TABLE plan_decisions DISABLE TRIGGER USER"))
    db.execute(text("UPDATE plan_decisions SET decision = 'started' WHERE number = 3"))
    db.execute(text("ALTER TABLE plan_decisions ENABLE TRIGGER USER"))
    db.commit()
    assert client.get(BASE + "/decisions").json()["unchanged"] is False


@pytest.mark.parametrize("body", [{"decision": "approved"}, {"decision": "stopped", "plan": SHOWN},
                                  {"decision": "maybe", "plan": SHOWN}])  # fmt: skip
def test_a_decision_needs_the_right_parts(client, auth_headers, body):
    assert client.post(BASE + "/decisions", json=body, headers=auth_headers).status_code == 422


def test_an_old_plan_is_no_longer_valid():
    plan = d.replay(WINDY, {}, 0)
    assert plan["validUntil"] == "2026-09-24T00:00:00+06:00"
    assert not d.is_expired(plan, datetime(2026, 9, 23, 17, tzinfo=UTC))
    assert d.is_expired(plan, datetime(2026, 9, 23, 18, tzinfo=UTC)) and d.is_expired({})


def test_two_false_hours_are_noticed_at_every_place_of_the_day():
    x = d.saved_day(date(2026, 9, 23))
    assert d.data_check(x)["ok"]
    held = [d.data_check(p._altered(x, slice(h, h + 2), 1.2)) for h in range(23)]
    assert not any(h["ok"] for h in held)


def test_the_ai_guards_better_than_simple_ways_at_the_same_rate_of_false_alarms(year):
    ways = year["guard"]["ways"]
    simple = [ways[k] for k in ("week", "yesterday", "formulaStrict")]
    # else the comparison would not be fair; the strict formula may even give more
    assert all(-5 <= w["falseAlarms"] - ways["ai"]["falseAlarms"] <= 6 for w in simple)
    for change in ("wholeDay15", "wholeDayLow15"):
        assert ways["ai"][change] > 90
        assert max(w[change] for w in simple) < ways["ai"][change] - 10
    assert ways["ai"]["falseAlarms"] == year["dataCheck"]["daysHeld"]


def test_zones_two_sources_agree_and_less_is_left_when_zones_cannot_help_each_other(year):
    z, ended = year["zones"], year["zones"]["eveningCutsEndedPct"]
    assert z["sameAsLog"] > 0.95 and len(z["zones"]) == 9
    assert ended["even"] < ended["worstFirst"] < ended["free"]
    for key in ("demandSharePct", "cutSharePct"):
        assert sum(v[key] for v in z["zones"]) == pytest.approx(100, abs=0.5)


def test_where_to_start_follows_the_cuts_but_keeps_a_ceiling():
    share = np.array([0.5, 0.3, 0.2])
    np.testing.assert_allclose(p._where_to_start(np.zeros(3), share), share)
    chosen = p._where_to_start(np.array([0.0, 1.0, 9.0]), share)
    assert chosen.sum() == pytest.approx(1) and (chosen <= p.ZONE_MOST * share + 1e-9).all()
    assert chosen[2] == pytest.approx(0.4)


def test_the_timetable_brings_most_of_the_value(year):
    worth = year["timetableWorth"]
    assert worth["bdtPerYear"] > 0 and worth["ofDailyPlanPct"] <= 100


def test_a_timetable_cannot_be_as_careful_as_a_daily_plan(year):
    m, strict = year["methods"], year["noSpareOilGwh"]
    assert strict["timetable"] < strict["carefulTable"] < strict["careful"] <= strict["wind"]
    assert m["carefulTable"]["peakCutMw"] < m["timetable"]["peakCutMw"]
    assert m["timetable"]["peakCutMw"] < m["mix"]["peakCutMw"] < m["both"]["peakCutMw"]
    assert 0 < year["timetableWorth"]["mixDays"] < year["days"] / 2
    # The page says that a daily plan does not pay on top of a timetable.
    adds = year["timetableWorth"]["dailyPlanAddsBdtPerYear"]
    assert 0 < adds < year["economics"]["moveRunBdtPerYear"]


def test_small_false_days_pass_but_do_little_harm(year):
    rows = year["falseDays"]
    assert len(rows) == 8 and min(r["noticedPct"] for r in rows) < 10  # published, not hidden
    assert all(r["worsePeakDays"] <= 2 and r["peakCutMw"] > 600 for r in rows)


def test_a_plain_formula_is_a_fair_rival_but_plans_less_well(year):
    rival = year["plainFormula"]
    assert rival["missPct"] < year["unusualDays"]["yesterdayMissPct"]  # a real rival, no straw man
    assert rival["peakCutMw"] < year["methods"]["both"]["peakCutMw"]


def test_a_stop_during_the_day_drops_only_what_comes_later():
    change, off = np.arange(24.0), np.zeros(24)
    same, was = d._stopped_early(change, off)
    assert not was and (same == change).all()
    off[5:7] = -0.09  # two hours in a row, seen at 7 am, dropped from 8 am
    kept, was = d._stopped_early(change, off)
    assert was and (kept[:8] == change[:8]).all() and not kept[8:].any()


def test_slow_drift_is_measured_with_a_forecast_made_from_the_false_days(year):
    by = {(r["kind"], r["falseByPct"]): r["noticedPct"] for r in year["falseDays"]}
    assert by["slow", 10] < by["day", 10] / 2 and by["slow", -10] < 10  # hard to see, and we say so


def test_the_data_check_names_the_whole_day_and_the_widest_hour():
    x = d.saved_day(date(2026, 8, 30))
    widest = 100 * abs(x.before.sum(axis=1) / x.before_expected - 1).max()
    assert f"widest hour {widest:.0f} %" in d.data_check(x)["why"]
