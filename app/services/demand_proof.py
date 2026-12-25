"""Proof for the grid planner: a year with new wind farms at sea, and safety drills.

`compute()` replays every usable day of 2026 with wind from the first ten farms of the Sea Atlas.
Plans see only the wind forecast of the day before; scores use the wind of the day itself (ERA5),
and the power plants' real output. It is a simulation: the farms do not exist. `saved()` is its
stored result, which a test recomputes. `drills()` attacks the safety rules, each time it is called.
"""

import json
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

import numpy as np

from app.core.errors import AppError, NotFoundError
from app.physics import flex
from app.services import demand_service as d

WIND_MW = 1000.0
MIX_FROM = 0.05  # the mix sends a new plan if the AI expects this much more or less than last week
DRILL_DAY = date(2026, 8, 30)
FILE = d.DATA / "demand_wind_backtest.json"
KEYS = ("outageAvoidedMwh", "oilAvoidedMwh", "fuelSavedBdt", "co2AvoidedT", "gasAddedMwh")


def _usable() -> list[d.DayInput]:
    return [d.saved_day(date.fromisoformat(name)) for name in d.days()["days"] if name >= "2026"]


def _one(change: np.ndarray, hours: np.ndarray) -> list[float]:
    """KEYS, then value (BDT), peak cut (MW) and power cuts that day (MWh)."""
    s, usage = d._score(change, hours), hours.sum(axis=1)
    value = s["fuelSavedBdt"] + s["outageAvoidedMwh"] * 1000 * d.fuel().oil_bdt
    peak = usage.max() - (usage + change).max()
    return [*(s[k] for k in KEYS), value, float(peak), float(hours[:, d.SHED].sum())]


def _summary(rows: list[list[float]]) -> dict[str, Any]:
    t = np.array(rows)
    total = t.sum(axis=0)
    return {
        "outageAvoidedGwh": round(total[0] / 1000, 1),
        "outageAvoidedPct": round(100 * total[0] / total[7], 1),
        "oilAvoidedGwh": round(total[1] / 1000, 1),
        "fuelSavedBdt": round(total[2]),
        "co2AvoidedT": round(total[3]),
        "gasAddedGwh": round(total[4] / 1000, 1),
        "valueBdt": round(total[5]),
        "peakCutMw": round(t[:, 6].mean()),
        "worsePeakDays": int((t[:, 6] < -1).sum()),
    }


def _likely_range(rows: list[list[float]]) -> dict[str, list[float]]:
    """95 % range if the year had been made of other fortnights like these (block bootstrap)."""
    t, block, rng = np.array(rows), 14, np.random.default_rng(2026)
    starts = rng.integers(0, len(t) - block, (2000, len(t) // block))
    days = (starts[:, :, None] + np.arange(block)).reshape(2000, -1)
    s = t[days].sum(axis=1)

    def ends(x: np.ndarray, digits: int = 0) -> list[float]:
        return [round(float(v), digits) for v in np.percentile(x, [2.5, 97.5])]

    return {
        "outageAvoidedPct": ends(100 * s[:, 0] / s[:, 7], 1),
        "peakCutMw": ends(s[:, 6] / days.shape[1]),
    }


def _altered(x: d.DayInput, hour: int | slice, factor: float) -> d.DayInput:
    before = x.before.copy()
    before[hour] *= factor
    return replace(x, before=before)


def _data_check_test(days: list[d.DayInput]) -> dict[str, Any]:
    """Change real data on purpose and count how often it is noticed."""
    clean = [x for x in days if d.data_check(x)["ok"]]

    def caught(change: Callable[[d.DayInput, int], d.DayInput]) -> float:
        hits = [not d.data_check(change(x, i))["ok"] for i, x in enumerate(clean)]
        return round(100 * sum(hits) / len(hits))

    def hour(factor: float) -> Callable[[d.DayInput, int], d.DayInput]:
        return lambda x, i: _altered(x, 7 * i % 24, factor)

    def two_hours(factor: float) -> Callable[[d.DayInput, int], d.DayInput]:
        return lambda x, i: _altered(x, slice(7 * i % 23, 7 * i % 23 + 2), factor)

    def whole_day(factor: float) -> Callable[[d.DayInput, int], d.DayInput]:
        return lambda x, i: _altered(x, slice(None), factor)

    return {
        "daysHeld": len(days) - len(clean),
        "caughtPct": {
            "oneHour10": caught(hour(1.10)),
            "oneHour15": caught(hour(1.15)),
            "oneHour20": caught(hour(1.20)),
            "oneHour30": caught(hour(1.30)),
            "oneHour50": caught(hour(1.50)),
            "twoHours15": caught(two_hours(1.15)),
            "twoHours30": caught(two_hours(1.30)),
            "wholeDay15": caught(whole_day(1.15)),
            "wholeDayLow15": caught(whole_day(0.85)),
            "wholeDay30": caught(whole_day(1.30)),
        },
    }


# The same check with a simple expectation instead of the AI's. As for the AI, each limit is the
# gap that 99 % of the real days of 2024 and 2025 stayed under: day, hour, jump, pair.
SIMPLE_LIMITS = {
    "week": (0.233, 0.236, 0.100, 0.102),
    "yesterday": (0.170, 0.410, 0.141, 0.140),
}


@lru_cache
def _formula() -> dict[str, Any]:
    return json.loads((d.DATA / "guard_formula.json").read_text(encoding="utf-8"))


def _plain_formula(day: date, lags: np.ndarray, warmer: float) -> np.ndarray:
    """The strongest rival without AI: a straight line from yesterday, the same day last week, the
    change of temperature and the weekday. Fitted on the same two years as the AI."""
    level, weekday = float(lags.mean()), np.eye(7)[day.weekday()]
    w = np.array(_formula()["weights"])
    return level * (
        w[:, 0] * lags[-1] / level + w[:, 1] * lags[0] / level + w[:, 2] * warmer / 10
        + w[:, 3:] @ weekday
    )  # fmt: skip


def _guard(days: list[d.DayInput]) -> dict[str, Any]:
    """Is the AI needed to notice false data? Same false days, same rate of false alarms."""
    log = d.saved_log()
    limits = {"ai": (d.DAY_LIMIT, d.TRUST_LIMIT, d.JUMP_LIMIT, d.PAIR_LIMIT)} | SIMPLE_LIMITS
    limits["formula"] = tuple(_formula()["limits"])
    changes = {"wholeDay15": (24, 1.15), "wholeDayLow15": (24, 0.85), "twoHours15": (2, 1.15)}
    pairs: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {name: [] for name in limits}
    for x in days:
        i = log.index(x.day) - 1  # the day whose data is checked
        if x.before_expected is None or i < 7:
            continue
        guesses = {
            "ai": x.before_expected,
            "week": log.demand()[i - 7 : i].mean(axis=0),
            "yesterday": log.demand()[i - 1],
            "formula": _plain_formula(
                log.start + timedelta(days=i),
                log.demand()[i - 7 : i],
                float(log.temperature[i].mean() - log.temperature[i - 1].mean()),
            ),
        }
        for name, guess in guesses.items():
            pairs[name].append((log.demand()[i], guess))

    def noticed(real: np.ndarray, guess: np.ndarray, most: tuple[float, ...]) -> bool:
        sizes = d.gaps(real / guess - 1)
        return any(abs(v) > m for (v, _), m in zip(sizes, most, strict=True))

    def score(name: str, most: tuple[float, ...]) -> dict[str, Any]:
        clean = [p for p in pairs[name] if not noticed(*p, most)]
        row: dict[str, Any] = {"falseAlarms": len(pairs[name]) - len(clean)}
        for change, (hours, factor) in changes.items():
            hits = 0
            for k, (real, guess) in enumerate(clean):
                false, start = real.copy(), 7 * k % (25 - hours)
                false[start : start + hours] *= factor
                hits += noticed(false, guess, most)
            row[change] = round(100 * hits / len(clean))
        return row

    out = {name: score(name, most) for name, most in limits.items()}
    # In favour of the formula: stricter limits, until it gives as many false alarms as the AI.
    # They are chosen with the year known, which nobody could do in real life.
    for cut in np.arange(1, 0.5, -0.01):
        row = score("formula", tuple(m * cut for m in limits["formula"]))
        if row["falseAlarms"] >= out["ai"]["falseAlarms"]:
            out["formulaStrict"] = row
            break
    return {"days": len(pairs["ai"]), "ways": out}


def _yearly(cost: float, interest: float, years: int) -> float:
    return cost * interest / (1 - (1 + interest) ** -years)


def _economics(both: dict[str, Any], wind: dict[str, Any], move: dict[str, Any], n: int) -> dict:
    a = d.assumptions()
    p, w, b = a["programme"], a["seaWind"], a["business"]
    rate, year = p["bdtPerUsd"]["value"], 365 / n
    kw = 1000 * sum(float(x["mw"]) for x in a["loads"])
    setup, run = kw * p["enableUsdPerKw"]["value"] * rate, kw * p["runUsdPerKwYear"]["value"] * rate
    build = WIND_MW * 1000 * w["buildUsdPerKw"]["value"] * rate
    keep = build * w["runPctOfBuild"]["value"] / 100
    extra = (both["valueBdt"] - wind["valueBdt"]) * year
    gas = a["fuel"]["importedGasBdtPerKwh"]["value"] - a["fuel"]["gasBdtPerKwh"]["value"]
    dear = (both["gasAddedGwh"] - wind["gasAddedGwh"]) * 1e6 * year * gas
    managed = _yearly(setup, b["interestPct"] / 100, b["programmeYears"]) + run
    fee, own = b["feeBdtPerKwYear"], b["variableBdtPerKwYear"]
    usd100 = 100e6 * rate
    mix = b["usd100m"]
    plans, visits = ("enterprise", "business"), mix["studies"]

    def payback(cost: float, value: float, running: float) -> float | None:
        return round(cost / (value - running), 1) if value > running else None

    return {
        "enabledMw": round(kw / 1000),
        "windBuildBdt": round(build),
        "windRunBdtPerYear": round(keep),
        "windValueBdtPerYear": round(wind["valueBdt"] * year),
        "windPaybackYears": payback(build, wind["valueBdt"] * year, keep),
        "moveSetupBdt": round(setup),
        "moveRunBdtPerYear": round(run),
        "moveExtraValueBdtPerYear": round(extra),
        "movePaybackYears": payback(setup, extra, run),
        # If all the gas had to be imported at today's price
        "movePaybackDearGasYears": payback(setup, extra - dear, run),
        "bothPaybackYears": payback(build + setup, both["valueBdt"] * year, keep + run),
        "bothValueBdtPerYear": round(both["valueBdt"] * year),
        # What one managed kW costs the country in a year, everything included
        "managedBdtPerKwYear": round(managed / kw),
        "managedBdtPerKwhMoved": round(managed / (move["movedMwh"] * year * 1000), 2),
        "managedBdtPerKwhCutAvoided": round(managed / (move["outageAvoidedGwh"] * year * 1e6), 1),
        "movedFuelBdtPerKwhCutAvoided": round(
            -move["fuelSavedBdt"] / (move["outageAvoidedGwh"] * 1e6), 1
        ),
        # What it would mean for AEOLUS as a company, at an assumed fee
        "feeBdtPerKwYear": fee,
        "ownCostBdtPerKwYear": own,
        "breakEvenMw": round(b["teamBdtPerYear"] / (fee - own) / 1000),
        "feeShareOfValuePct": round(100 * fee * kw / (move["valueBdt"] * year), 1),
        "usd100mManagedMw": int(round(usd100 / fee / 1000, -2)),
        # One way to reach 100 million dollars a year, in dollars for each kind of income
        "usd100mMix": {
            "managed": round(mix["managedMw"] * 1000 * fee / rate),
            **{k: mix[k]["count"] * mix[k]["usdPerMonth"] * 12 for k in plans},
            "studies": visits["count"] * visits["usd"],
        },
    }


CAREFUL = d.Limits(careful=True)


def _known_at_eight(x: d.DayInput, known: int = 20) -> d.DayInput:
    """What an office knows at 8 pm: the last four hours of the day are still the model's guess."""
    if x.before_expected is None:
        return x
    lags = x.lags.copy()
    last = slice(known - 4, known)
    level = lags[-1, last].sum() / x.before_expected[last].sum()  # how the evening began
    lags[-1, known:] = level * x.before_expected[known:]
    return replace(x, lags=lags)


def _unusual_days(t: np.ndarray) -> dict[str, Any]:
    """The fifth of all days on which the AI expects something else than the last week."""
    top = t[np.argsort(-t[:, 0])[: len(t) // 5]]
    return {
        "days": len(top),
        "missPct": round(float(top[:, 1].mean()), 1),
        "weekMissPct": round(float(top[:, 2].mean()), 1),
        "formulaMissPct": round(float(top[:, -1].mean()), 1),
        "yesterdayMissPct": round(float(top[:, 3].mean()), 1),  # these days are chosen against the
        # last week, so "same as yesterday" is the fairer rival
        "peakCutMw": {k: round(float(top[:, 4 + i].mean())) for i, k in enumerate(UNUSUAL_WAYS)},
    }


UNUSUAL_WAYS = ("both", "week", "timetable", "yesterday")


def _careful_plan(methods: dict[str, Any], n: int) -> dict[str, Any]:
    """What the careful plan adds to the wind, and when the set-up of moved use is paid back."""
    p, year = d.assumptions()["programme"], 365 / n
    kw, rate = 1000 * sum(float(x["mw"]) for x in d.assumptions()["loads"]), p["bdtPerUsd"]["value"]
    extra = (methods["careful"]["valueBdt"] - methods["wind"]["valueBdt"]) * year
    left = extra - kw * p["runUsdPerKwYear"]["value"] * rate
    setup = kw * p["enableUsdPerKw"]["value"] * rate
    return {
        "extraValueBdtPerYear": round(extra),
        "paybackYears": round(setup / left, 1) if left > 0 else None,
    }


def _cut_price(methods: dict[str, Any], strict: dict[str, float], n: int) -> dict[str, Any]:
    """If oil plants have no spare power: is moving use still worth it when a unit that is cut off
    costs people more than the price of oil power? Pays back in years, and where the gain ends."""
    p, year = d.assumptions()["programme"], 365 / n
    kw, rate = 1000 * sum(float(x["mw"]) for x in d.assumptions()["loads"]), p["bdtPerUsd"]["value"]
    setup, run = kw * p["enableUsdPerKw"]["value"] * rate, kw * p["runUsdPerKwYear"]["value"] * rate
    oil, out = d.fuel().oil_bdt, {}
    for name, key in (("normal", "both"), ("careful", "careful")):
        gain = (methods[key]["valueBdt"] - methods["wind"]["valueBdt"]) * year - run
        added = (strict["wind"] - strict[key]) * year * 1000  # kWh of extra cuts in a year
        left = {str(price): gain - added * (price - oil) for price in CUT_PRICES}
        out[name] = {
            "paybackYears": {k: round(setup / v, 1) if v > 0 else None for k, v in left.items()},
            "noGainAboveBdt": round(oil + gain / added) if added > 0 else None,
        }
    out["spareOil"] = {}
    for name, key in (("normal", "both"), ("careful", "careful")):
        worth = (methods[key]["valueBdt"] - methods["wind"]["valueBdt"]) * year - run
        more = (methods[key]["outageAvoidedGwh"] - methods["wind"]["outageAvoidedGwh"]) * 1e6 * year
        out["spareOil"][name] = {
            str(price): round(setup / (worth + more * (price - oil)), 1) for price in CUT_PRICES
        }
    # The wind farms alone: worth more to the country when each cut costs more than oil power.
    wind, sea = methods["wind"], d.assumptions()["seaWind"]
    build = WIND_MW * 1000 * sea["buildUsdPerKw"]["value"] * rate
    keep, ended = build * sea["runPctOfBuild"]["value"] / 100, wind["outageAvoidedGwh"] * 1e6 * year
    out["wind"] = {
        "paybackYears": {
            str(p): round(build / (wind["valueBdt"] * year + ended * (p - oil) - keep), 1)
            for p in CUT_PRICES
        }
    }
    return out


def _timetable_worth(methods: dict[str, Any], n: int) -> dict[str, Any]:
    """The cheap first step: one timetable a month, no new meters. We know no price for it, so
    this says what it would bring, and how much a year it may cost before the gain is gone."""
    year = 365 / n

    def adds(key: str) -> float:
        return (methods[key]["valueBdt"] - methods["wind"]["valueBdt"]) * year

    return {
        "bdtPerYear": round(adds("timetable")),
        "ofDailyPlanPct": round(100 * adds("timetable") / adds("both")),
        "peakCutMw": methods["timetable"]["peakCutMw"] - methods["wind"]["peakCutMw"],
        "dailyPlanAddsBdtPerYear": round(adds("both") - adds("timetable")),
    }


def _false_days(days: list[d.DayInput]) -> list[dict[str, Any]]:
    """Whole false days of several sizes: how many are noticed, and what the others would do."""

    def slow(x: d.DayInput, top: float) -> d.DayInput:
        rise = 1 + top * np.arange(1, 8) / 7  # a little more false on each of the last 7 days
        return replace(x, lags=x.lags * rise[:, None], before=x.before * rise[-1])

    def noticed_on_the_way(x: d.DayInput, top: float) -> bool:
        """The check runs every morning, and its forecast comes from the false days before."""
        log = d.saved_log()
        i = log.index(x.day)
        use = log.demand()[i - 14 : i] * np.r_[np.ones(7), 1 + top * np.arange(1, 8) / 7][:, None]
        for k in range(7, 14):
            at = i - 14 + k
            guess = d.expect(
                log.start + timedelta(days=at), use[k - 7 : k], *log.temperature[at - 1 : at + 1]
            )
            limits = (d.DAY_LIMIT, d.TRUST_LIMIT, d.JUMP_LIMIT, d.PAIR_LIMIT)
            found = zip(d.gaps(use[k] / guess - 1), limits, strict=True)
            if any(abs(size) > most for (size, _), most in found):
                return True
        return False

    def day(x: d.DayInput, by: float) -> d.DayInput:
        lags = x.lags.copy()
        lags[-1] *= 1 + by
        return replace(x, lags=lags, before=x.before * (1 + by))

    out = []
    for kind, change, by in (
        *(("day", day, v) for v in (0.05, -0.05, 0.1, -0.1, 0.15, -0.15)),
        *(("slow", slow, v) for v in (0.1, -0.1)),
    ):
        passed, cut = 0, []
        if kind == "slow":  # weeks without a false alarm, else that alarm would be counted
            first = d.saved_log().start + timedelta(days=14)
            clean = [x for x in days if x.day >= first and not noticed_on_the_way(x, 0)]
        else:
            clean = [x for x in days if d.data_check(x)["ok"]]
        for x in clean:
            false = change(x, by)
            if noticed_on_the_way(x, by) if kind == "slow" else not d.data_check(false)["ok"]:
                continue
            passed += 1
            plan = d._plan(false, d.forecast(false), {}, WIND_MW).change - WIND_MW * x.sea_real  # type: ignore[operator]
            use = x.actual.sum(axis=1)  # type: ignore[union-attr]
            cut.append(float(use.max() - (use + plan).max()))
        out.append(
            {
                "kind": kind,
                "falseByPct": round(100 * by),
                "noticedPct": round(100 * (1 - passed / len(clean))),
                "peakCutMw": round(float(np.mean(cut))) if cut else None,
                "worsePeakDays": sum(v < -1 for v in cut),
                "daysNotNoticed": passed,
            }
        )
    return out


CUT_PRICES = (70, 227)  # taka for one unit cut off: an estimate of 2010, and RAPID's of 2026


def _outside_check() -> dict[str, float]:
    """Do we read the grid log right? An independent study counted the same three months."""
    theirs, log = d.assumptions()["powerCuts"]["notDeliveredGwh"], d.saved_log()
    first, last = (log.index(date.fromisoformat(theirs[k])) for k in ("from", "to"))
    ours = float(log.hours[first : last + 1, :, d.SHED].sum()) / 1000
    return {"oursGwh": round(ours, 1), "theirsGwh": theirs["value"]}


@lru_cache
def zone_log() -> dict[str, Any]:
    return json.loads((d.DATA / "grid_zones.json").read_text(encoding="utf-8"))


ZONE_HOUR = 21  # the zone table has one value a day; it fits the national log at 9 pm
ZONE_MOST = 2.0  # one zone may hold at most this many times its share of all flexible users


def _where_to_start(cuts: np.ndarray, share: np.ndarray) -> np.ndarray:
    """Shares of the flexible users per zone: more where cuts were worst lately, with a ceiling."""
    if cuts.sum() <= 0:
        return share
    out, left = np.zeros(len(share)), 1.0
    for _ in range(len(share)):
        room = ZONE_MOST * share - out
        want = np.where(room > 1e-9, cuts, 0.0)
        if left < 1e-9 or want.sum() <= 0:
            break
        out += np.minimum(left * want / want.sum(), room)
        left = 1 - float(out.sum())
    return out + share * max(left, 0.0)


def _zones() -> dict[str, Any]:
    """Our plan knows national totals only. What is left of it if no zone could help another?

    Moved use alone, at 9 pm, on every day with cuts. `free`: power can go anywhere. `even`: it
    stays in its zone, users spread like demand. `worstFirst`: the same, but users are signed up
    where the cuts of the last four weeks were worst."""
    raw, log = zone_log(), d.saved_log()
    table = {date.fromisoformat(k): np.array(v, float) for k, v in raw["days"].items()}
    when = sorted(table)
    use, cut = (np.array([table[k][i] for k in when]) for i in (0, 1))
    national = np.array([log.hours[log.index(k), ZONE_HOUR, d.SHED] for k in when])
    ended, total, days = dict.fromkeys(("free", "even", "worstFirst"), 0.0), 0.0, 0
    for j, day in enumerate(when):
        if j < 20 or cut[j].sum() <= 0 or not log.complete[log.index(day)]:
            continue
        x = d.saved_day(day)
        less = max(-float(d._plan(x, d.forecast(x), {}, 0.0).change[ZONE_HOUR]), 0.0)
        past = slice(max(0, j - 28), j)
        share = use[past].sum(axis=0) / use[past].sum()
        chosen = _where_to_start(cut[past].sum(axis=0), share)
        ended["free"] += min(less, float(cut[j].sum()))
        ended["even"] += float(np.minimum(less * share, cut[j]).sum())
        ended["worstFirst"] += float(np.minimum(less * chosen, cut[j]).sum())
        total, days = total + float(cut[j].sum()), days + 1
    own = 100 * cut.sum(axis=0) / use.sum(axis=0)
    return {
        "from": when[0].isoformat(),
        "to": when[-1].isoformat(),
        "days": len(when),
        "cutDays": days,
        "sameAsLog": round(float(np.corrcoef(cut.sum(axis=1), national)[0, 1]), 2),
        "zones": [
            {
                "name": name,
                "demandSharePct": round(float(100 * use[:, i].sum() / use.sum()), 1),
                "cutSharePct": round(float(100 * cut[:, i].sum() / cut.sum()), 1),
                "cutOfOwnPct": round(float(own[i]), 1),
            }
            for i, name in enumerate(raw["zones"])
        ],
        "eveningCutsEndedPct": {k: round(100 * v / total, 1) for k, v in ended.items()},
        "leftPct": {k: round(100 * ended[k] / ended["free"]) for k in ("even", "worstFirst")},
    }


def compute() -> dict[str, Any]:
    names = ("move", "wind", "both", "rule", "half", "quarter", "late")
    names += ("timetable", "week", "yesterday", "careful", "early", "betterRule")
    names += ("carefulTable", "mix", "formula")
    formula_miss: list[float] = []
    idle = 0  # days on which the careful plan moves nothing
    timetables = d._timetables(d.saved_log(), {}, known=False)
    careful_tables = d._timetables(d.saved_log(), {}, known=False, careful=True)
    messages = 0  # days on which the mix sends a new plan
    strict = dict.fromkeys(
        ("move", "wind", "both", "rule", "timetable", "week", "careful", "betterRule")
        + ("carefulTable", "mix"),
        0.0,
    )
    unusual: list[list[float]] = []  # how special the AI expects the day to be, and what it gained
    early_miss, normal_miss = [], []
    sealed_miss: list[float] = []  # a forecast made as early as the first sealed one
    top = dict.fromkeys(("before", "wind", "both"), 0.0)  # the one highest hour of the year
    rows: dict[str, list[list[float]]] = {k: [] for k in names}
    months = [[0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(12)]
    misses, moved, checked, limited = [], 0.0, 0, 0
    days = _usable()
    for x in days:
        assert x.actual is not None and x.sea_real is not None and x.sea_forecast is not None
        expected, loads = d.forecast(x), d.flex_loads(x.day, {})
        blown, none = WIND_MW * x.sea_real, np.zeros(24)
        alone, plan = d._plan(x, expected, {}, 0.0), d._plan(x, expected, {}, WIND_MW)
        if alone.problems or plan.problems:
            raise RuntimeError(f"unsafe plan on {x.day}: {alone.problems + plan.problems}")
        at_eight = d.forecast(_known_at_eight(x))
        plain = _plain_formula(x.day, x.lags, float(x.temp.mean() - x.temp_before.mean()))
        special = abs(float(expected.mean() / x.lags.mean()) - 1) > MIX_FROM
        messages += special
        checked += 1
        limited += plan.share_used < 1
        moved += float(np.maximum(-alone.change, 0).sum())
        misses.append(np.abs(x.sea_real - x.sea_forecast).mean())
        changes = {
            "move": alone.change,
            "wind": none - blown,
            "both": plan.change - blown,
            "rule": d._rule_of_thumb(loads) - blown,
            "betterRule": d._rule_of_thumb(loads, *d.BETTER_RULE) - blown,
            "half": plan.change * 0.5 - blown,
            "quarter": plan.change * 0.25 - blown,
            "late": np.roll(plan.change, 1) - blown,
            "timetable": timetables[x.day.month] - blown,
            "week": d._plan(x, x.lags.mean(axis=0), {}, WIND_MW).change - blown,
            "yesterday": d._plan(x, x.lags[-1], {}, WIND_MW).change - blown,
            # adds nothing in the hours in which power was cut the day before
            "careful": d._plan(x, expected, {}, WIND_MW, CAREFUL).change - blown,
            "early": d._plan(x, at_eight, {}, WIND_MW).change - blown,
            "formula": d._plan(x, plain, {}, WIND_MW).change - blown,
            "carefulTable": careful_tables[x.day.month] - blown,
            # the timetable on normal days, a new plan when the AI expects an unusual one
            "mix": (plan.change if special else timetables[x.day.month]) - blown,
        }
        real = x.actual.sum(axis=1)
        formula_miss.append(100 * float(np.mean(np.abs(plain - real) / real)))
        idle += bool(np.abs(changes["careful"] + blown).max() < 1)
        early_miss.append(100 * float(np.mean(np.abs(at_eight - real) / real)))
        at_five = d.forecast(_known_at_eight(x, 15))
        sealed_miss.append(100 * float(np.mean(np.abs(at_five - real) / real)))
        normal_miss.append(100 * float(np.mean(np.abs(expected - real) / real)))
        top["before"] = max(top["before"], float(real.max()))
        for k in ("wind", "both"):
            top[k] = max(top[k], float((real + changes[k]).max()))
        for k in strict:
            strict[k] += d._score(changes[k], x.actual, spare_oil=False)["outageAvoidedMwh"]
        for k, change in changes.items():
            rows[k].append(_one(change, x.actual))
        week = x.lags.mean(axis=0)
        unusual.append(
            [
                abs(float(expected.mean() / week.mean()) - 1),  # known the evening before
                normal_miss[-1],
                100 * float(np.mean(np.abs(week - real) / real)),
                100 * float(np.mean(np.abs(x.lags[-1] - real) / real)),
                *(rows[k][-1][6] for k in UNUSUAL_WAYS),
                formula_miss[-1],
            ]
        )
        m = months[x.day.month - 1]
        m[0] += rows["both"][-1][7]
        m[1] += rows["wind"][-1][0]
        m[2] += rows["both"][-1][0]
        m[3] += float(x.sea_real.mean())
        m[4] += 1
    n = len(rows["both"])
    methods = {k: _summary(v) for k, v in rows.items()}
    return {
        "windMw": round(WIND_MW),
        "days": n,
        "from": days[0].day.isoformat(),
        "to": days[-1].day.isoformat(),
        "outageGwh": round(sum(r[7] for r in rows["both"]) / 1000, 1),
        "windGwh": round(sum(WIND_MW * float(x.sea_real.sum()) for x in days) / 1000),  # type: ignore[union-attr]
        "windSharePct": round(100 * float(np.mean([x.sea_real for x in days])), 1),
        "windMissPoints": round(100 * float(np.mean(misses)), 1),
        "plansChecked": checked,
        "plansMadeSmaller": limited,
        "methods": methods,
        "range": _likely_range(rows["both"]),
        "noSpareOilGwh": {k: round(v / 1000, 1) for k, v in strict.items()},
        "highestHourMw": {k: round(v) for k, v in top.items()},
        "madeAtEight": {
            "missPct": round(float(np.mean(early_miss)), 1),
            "missPctAtFive": round(float(np.mean(sealed_miss)), 1),  # 15 hours known
            "missPctAtMidnight": round(float(np.mean(normal_miss)), 1),
        },
        "unusualDays": _unusual_days(np.array(unusual)),
        "carefulPlan": _careful_plan(methods, n) | {"idleDays": idle},
        "plainFormula": {
            "missPct": round(float(np.mean(formula_miss)), 1),
            "peakCutMw": methods["formula"]["peakCutMw"],
        },
        "cutPrice": _cut_price(methods, strict, n),
        "outsideCheck": _outside_check(),
        "zones": _zones(),
        "timetableWorth": _timetable_worth(methods, n) | {"mixDays": messages},
        "falseDays": _false_days(days),
        "dataCheck": _data_check_test(days),
        "guard": _guard(days),
        "drillsAllYear": _drills_all_year(days),
        "months": [
            {
                "month": i + 1,
                "outageGwh": round(m[0] / 1000, 1),
                "windAvoidedGwh": round(m[1] / 1000, 1),
                "bothAvoidedGwh": round(m[2] / 1000, 1),
                "windSharePct": round(100 * m[3] / m[4], 1) if m[4] else None,
            }
            for i, m in enumerate(months)
        ],
        "economics": _economics(
            methods["both"], methods["wind"], methods["move"] | {"movedMwh": moved}, n
        ),
    }


@lru_cache
def saved() -> dict[str, Any]:
    return json.loads(FILE.read_text(encoding="utf-8"))


# --- drills ---------------------------------------------------------------------------------


def _drills_all_year(days: list[d.DayInput]) -> dict[str, Any]:
    """The same safety tests on every day: on how many days was each one stopped?"""
    stopped: dict[str, int] = {}
    for x in days:
        for r in drills(x.day)["drills"]:
            stopped[r["name"]] = stopped.get(r["name"], 0) + r["ok"]
    return {"days": len(days), "stopped": stopped}


def drills(day: date = DRILL_DAY) -> dict[str, Any]:
    """Try to break the planner in the ways that matter most to a control room."""
    x = d.saved_day(day)
    if x.sea_forecast is None:
        raise NotFoundError("There is no wind forecast for that day.", code="WIND_NOT_FOUND")
    expected, loads = d.forecast(x), d.flex_loads(x.day, {})
    started = time.perf_counter()
    plan = d.build_plan(x, {}, WIND_MW, data_checked=True)
    took = time.perf_counter() - started
    calm = expected - x.before[:, d.SOLAR] - x.before[:, d.WIND]
    windy = calm - WIND_MW * x.sea_forecast  # type: ignore[operator]
    good = {k.key: np.array(k.usual) for k in loads}
    first = loads[0]
    peak, low = int(windy.argmax()), int(np.argmin(np.where(first.allowed, windy, np.inf)))
    out: list[dict[str, Any]] = []

    def drill(name: str, expect: str, ok: bool, got: str) -> None:
        out.append({"name": name, "expect": expect, "ok": bool(ok), "got": got})

    def refused(
        name: str, rule: str, edit: Callable[[dict[str, np.ndarray]], None], **rules: Any
    ) -> None:
        """Passes only if the rule made for this mistake is the one that notices it."""
        use = {k: v.copy() for k, v in good.items()}
        edit(use)
        found = flex.check(windy, loads, use, max_added_mw=900, **rules)
        hit = [f.split(": ")[-1] for f in found if rule in f]
        drill(name, "Refused", bool(hit), f"Refused: {hit[0]}" if hit else "Accepted")

    def add(hour: int, mw: float) -> Callable[[dict[str, np.ndarray]], None]:
        def edit(use: dict[str, np.ndarray]) -> None:
            use[first.key][hour] += mw

        return edit

    refused("A plan that adds 3,000 MW to the peak hour", "higher peak", add(peak, 3000))
    refused("A plan that quietly cuts one group's energy", "full energy", add(low, -200))
    refused(
        "A plan that uses a closed hour",
        "operator has blocked",
        add(low, 60),
        blocked=np.arange(24) == low,
    )
    held = d.build_plan(x, {}, WIND_MW, d.Limits(max_added_mw=0))
    drill(
        "Somebody presses stop",
        "Nothing moves",
        not any(held["change"]),
        f"{max(map(abs, held['change']))} MW moved",
    )
    windless = float((calm + np.array(plan["change"])).max() - calm.max())
    drill(
        "All new wind farms fail at once",
        "No higher peak",
        windless <= 1,
        "Peak does not rise" if windless <= 1 else f"Peak {windless:+.0f} MW",
    )
    for name, bad in (
        ("A meter reads 30 % too high for one hour", _altered(x, 19, 1.3)),
        ("The whole day's data is 30 % too low", _altered(x, slice(None), 0.7)),
    ):
        made = d.build_plan(bad, {}, WIND_MW)
        waits = made["needsPerson"] and made["signature"] is None
        drill(name, "Waits for a person", waits, made["dataCheck"]["why"])
    changed = plan | {"change": [plan["change"][0] + 1, *plan["change"][1:]]}
    drill(
        "Someone changes one number in a finished plan",
        "Signature fails",
        d.is_genuine(plan) and not d.is_genuine(changed),
        "Signature fails" if not d.is_genuine(changed) else "Not noticed",
    )
    try:
        d.build_plan(replace(x, sea_forecast=None), {}, WIND_MW)
        drill("The wind forecast does not arrive", "No plan", False, "Made a plan anyway")
    except AppError as exc:
        drill(
            "The wind forecast does not arrive", "No plan", True, f"No plan: {exc.message.lower()}"
        )
    return {
        "day": day.isoformat(),
        "drills": out,
        "passed": sum(r["ok"] for r in out),
        "planMs": round(1000 * took, 1),
    }


# --- for other systems --------------------------------------------------------------------------


def _status(plan: dict[str, Any], approved: bool) -> str:
    """Stands in every file that leaves the page, so that nobody takes a simulation for an order."""
    done = "approved by an operator" if approved else "NOT approved by an operator"
    return f"Simulation, {done}. Valid until {plan['validUntil']}"


def as_event(plan: dict[str, Any], approved: bool) -> dict[str, Any]:
    """The plan in the shape of an OpenADR 3 event. The change per hour is in kW."""
    start = f"{plan['day']}T00:00:00+06:00"
    return {
        "programID": "aeolus-demand",
        "eventName": f"aeolus-{plan['planId']}{'' if approved else '-NOT-APPROVED'}",
        "aeolus": {
            "status": _status(plan, approved),
            "approved": approved,
            "validUntil": plan["validUntil"],
        },
        "payloadDescriptors": [
            {
                "objectType": "EVENT_PAYLOAD_DESCRIPTOR",
                "payloadType": "DISPATCH_SETPOINT_RELATIVE",
                "units": "KW",
            }
        ],
        "intervalPeriod": {"start": start, "duration": "PT1H"},
        "intervals": [
            {
                "id": h,
                "intervalPeriod": {
                    "start": f"{plan['day']}T{h:02d}:00:00+06:00",
                    "duration": "PT1H",
                },
                "payloads": [{"type": "DISPATCH_SETPOINT_RELATIVE", "values": [mw * 1000]}],
            }
            for h, mw in enumerate(plan["change"])
        ],
    }


def as_csv(plan: dict[str, Any], approved: bool) -> str:
    head = ["hour", "forecast_mw", "change_mw", *(f"{x['key']}_mw" for x in plan["loads"])]
    lines = [
        ",".join(
            str(v)
            for v in (
                h,
                plan["forecast"][h],
                plan["change"][h],
                *(x["planned"][h] for x in plan["loads"]),
            )
        )
        for h in range(24)
    ]
    note = f"# {plan['day']} plan {plan['planId']}. {_status(plan, approved)}"
    return "\n".join([note, ",".join(head), *lines]) + "\n"
