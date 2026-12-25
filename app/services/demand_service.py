"""Usage -> forecast -> control -> savings, for Bangladesh's national grid.

usage     hourly log of the grid operator (app/data/grid_log.json, plus the newest days read live)
forecast  app.physics.demand_model, day ahead: it only sees what was known the evening before
control   app.physics.flex, checked against the grid rules before anything is returned
savings   scored on what the power plants really did that day, not on the forecast

AEOLUS only advises. It has no connection to any switch, meter or plant.
"""

import contextlib
import hashlib
import hmac
import json
import logging
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import certifi
import httpx
import numpy as np
import redis

from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError
from app.physics import demand_model, flex, power
from app.physics.aep import GenericCurve
from app.services import atlas_service

logger = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parents[1] / "data"
DHAKA = timezone(timedelta(hours=6))
OIL, COAL, GAS, SOLAR, WIND, SHED = 1, 2, 0, 4, 5, 8
FUELS = ("gas", "liquid", "coal", "hydro", "solar", "wind", "nuclear", "imports")
TRUST_LIMIT = 0.18  # an hour further than this from its expected value waits for a person
DAY_LIMIT = 0.09  # and a whole day; 1 % of the real days of 2024 and 2025 were further off
JUMP_LIMIT = 0.09  # and one hour that stands out this much from its neighbours; from 2024-2025
PAIR_LIMIT = 0.10  # and two hours together, against the hours beside them; from 2024-2025
EVENING = range(17, 23)  # official peak hours, 5 pm to 11 pm
LIVE_PAGES = 5
GENERIC_SEA_CURVE = GenericCurve(rated_kw=6200.0, v_in=3.0, v_rated=10.5, v_out=25.0)  # class g62
LIVE_KEY, LIVE_TTL, LIVE_RETRY = "demand:live:v2", 3600, 600
LIVE_WAIT = 12  # seconds
EVENING_KNOWN = 14  # hours of a day that must be measured before the rest may be guessed


@lru_cache
def assumptions() -> dict[str, Any]:
    return json.loads((DATA / "demand_assumptions.json").read_text(encoding="utf-8"))


@lru_cache
def model() -> dict[str, Any]:
    raw = json.loads((DATA / "demand_model.json").read_text(encoding="utf-8"))
    for key in ("mean", "scale"):
        raw[key] = np.array(raw[key])
    raw["linear"] = {k: np.array(v) for k, v in raw["linear"].items()}
    raw["nets"] = [{k: np.array(v) for k, v in n.items()} for n in raw["nets"]]
    return raw


@dataclass(frozen=True)
class Log:
    start: date
    hours: np.ndarray  # days x 24 x 9, MW
    complete: np.ndarray  # bool per day
    temperature: np.ndarray  # day-ahead forecast, days x 24

    def index(self, day: date) -> int:
        i = (day - self.start).days
        if not 0 <= i < len(self.hours):
            raise NotFoundError("The grid log has no data for that day.", code="DAY_NOT_FOUND")
        return i

    def demand(self) -> np.ndarray:
        return self.hours.sum(axis=2)

    @property
    def last(self) -> date:
        return self.start + timedelta(days=len(self.hours) - 1)


@lru_cache
def saved_log() -> Log:
    raw = json.loads((DATA / "grid_log.json").read_text(encoding="utf-8"))
    return Log(
        date.fromisoformat(raw["start"]),
        np.array(raw["hours"], float),
        np.array(raw["complete"], bool),
        np.array(raw["temperature"], float),
    )


@lru_cache
def sea_wind() -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """{day: (real, forecast of the day before)}, share of full power of the ten best sea places,
    after the losses between turbines, in cables and from repairs."""
    raw = json.loads((DATA / "sea_wind_2026.json").read_text(encoding="utf-8"))
    return {
        d: (sea_share() * np.array(v["real"], float), sea_share() * np.array(v["forecast"], float))
        for d, v in raw["days"].items()
    }


def sea_share() -> float:
    return 1 - assumptions()["seaWind"]["lossPct"]["value"] / 100


# --- the flexible loads -----------------------------------------------------------------


def flex_loads(day: date, sizes: dict[str, float]) -> list[flex.FlexLoad]:
    out = []
    for item in assumptions()["loads"]:
        size = float(sizes.get(item["key"], item["mw"]))
        months = item.get("months")
        if size <= 0 or (months and day.month not in months):
            continue
        allowed = np.zeros(24, bool)
        allowed[item["allowedHours"]] = True
        shape = np.array(item["usualShape"], float)
        out.append(
            flex.FlexLoad(item["key"], shape / shape.max() * size, allowed, size * item["limit"])
        )
    return out


def fuel() -> flex.Fuel:
    f = assumptions()["fuel"]
    return flex.Fuel(
        oil_bdt=f["oilBdtPerKwh"]["value"],
        coal_bdt=f["coalBdtPerKwh"]["value"],
        gas_bdt=f["gasBdtPerKwh"]["value"],
        oil_kg=f["oilKgPerKwh"]["value"],
        coal_kg=f["coalKgPerKwh"]["value"],
        gas_kg=f["gasKgPerKwh"]["value"],
    )


# --- one day ------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayInput:
    day: date
    lags: np.ndarray  # demand of the 7 days before
    before: np.ndarray  # hours of the day before, 24 x 9
    temp_before: np.ndarray
    temp: np.ndarray
    actual: np.ndarray | None  # 24 x 9, when the day is over
    before_expected: np.ndarray | None = None  # what the model expected for the day before
    sea_real: np.ndarray | None = None
    sea_forecast: np.ndarray | None = None


def saved_day(day: date) -> DayInput:
    log = saved_log()
    i = log.index(day)
    if i < 8 or not log.complete[i]:
        raise NotFoundError("The grid log is incomplete for that day.", code="DAY_NOT_FOUND")
    sea = sea_wind().get(day.isoformat(), (None, None))
    before = expect(
        day - timedelta(days=1), log.demand()[i - 8 : i - 1], *log.temperature[i - 2 : i]
    )
    return DayInput(
        day, log.demand()[i - 7 : i], log.hours[i - 1], log.temperature[i - 1],
        log.temperature[i], log.hours[i], before, *sea,
    )  # fmt: skip


def expect(day: date, lags: np.ndarray, temp_before: np.ndarray, temp: np.ndarray) -> np.ndarray:
    features, level = demand_model.day_features(day, lags, temp_before, temp)
    return demand_model.predict(model(), features, level)


def forecast(x: DayInput) -> np.ndarray:
    return expect(x.day, x.lags, x.temp_before, x.temp)


def gaps(off: np.ndarray) -> list[tuple[float, int]]:
    """How far measured data is from what was expected, as (size, hour): the whole day, one hour,
    one hour against its neighbours, and two hours together against the hours beside them."""
    level = float(np.median(off))
    hour = int(np.abs(off - level).argmax())
    # The model's own miss changes slowly from hour to hour; a false reading is a sudden jump.
    around = np.concatenate([off[1:2], off, off[-2:-1]])
    jump = off - (around[:-2] + around[2:]) / 2
    spot = int(np.abs(jump).argmax())
    # Two false hours in a row hide each other from the jump test, so pairs are compared too.
    left = np.concatenate([off[2:3], off[:-2]])  # at the ends of the day only one side exists
    right = np.concatenate([off[2:], off[-3:-2]])
    step = (off[:-1] + off[1:]) / 2 - (left + right) / 2
    two = int(np.abs(step).argmax())
    return [
        (level, 0), (float(off[hour] - level), hour), (float(jump[spot]), spot),
        (float(step[two]), two),
    ]  # fmt: skip


def data_check(x: DayInput) -> dict[str, Any]:
    """Can yesterday's meter data be trusted? A false or broken reading stands out from what the
    model expected, either in some hours or as a shift of the whole day."""
    if x.before_expected is None:
        return {"ok": False, "why": "Yesterday's data could not be compared with a forecast"}
    found = gaps(x.before.sum(axis=1) / x.before_expected - 1)
    (level, _), (worst, hour), (jump, spot), (step, two) = found
    why = {
        0: f"The whole of yesterday is {100 * level:+.0f} % off",
        1: f"{hour:02d}:00 yesterday is {100 * worst:+.0f} % off",
        2: f"{spot:02d}:00 yesterday stands out by {100 * jump:+.0f} % from the hours next to it",
        3: f"{two:02d}:00 and {two + 1:02d}:00 yesterday stand out by {100 * step:+.0f} % from "
        "the hours beside them",
    }
    for i, limit in enumerate((DAY_LIMIT, TRUST_LIMIT, JUMP_LIMIT, PAIR_LIMIT)):
        if abs(found[i][0]) > limit:
            return {"ok": False, "why": why[i]}
    widest = 100 * float(np.abs(x.before.sum(axis=1) / x.before_expected - 1).max())
    return {"ok": True, "why": f"Whole day {100 * level:+.0f} %, widest hour {widest:.0f} % off"}


@dataclass(frozen=True)
class Limits:
    """What the control room allows. It can only make a plan smaller."""

    max_added_mw: float = 900.0
    blocked_hours: tuple[int, ...] = ()
    careful: bool = False  # add nothing in hours that had power cuts the day before

    def kwargs(self, cut_before: np.ndarray | None = None) -> dict[str, Any]:
        cap = min(self.max_added_mw, assumptions()["maxAddedMw"]["value"])
        blocked = np.isin(np.arange(24), self.blocked_hours)
        if self.careful and cut_before is not None:
            blocked = blocked | (cut_before > 0)
        return {"max_added_mw": cap, "blocked": blocked if blocked.any() else None}


NO_LIMITS = Limits()


def _plan(
    x: DayInput,
    expected: np.ndarray,
    sizes: dict[str, float],
    wind_mw: float,
    limits: Limits = NO_LIMITS,
) -> flex.Plan:
    """Uses only what is known the evening before: the forecasts, and yesterday's sun and wind."""
    calm = expected - x.before[:, SOLAR] - x.before[:, WIND]
    net, backup = calm, None
    if wind_mw > 0:
        if x.sea_forecast is None:
            raise NotFoundError("There is no wind forecast for that day.", code="WIND_NOT_FOUND")
        net, backup = calm - wind_mw * x.sea_forecast, calm
    return flex.optimise(
        net, flex_loads(x.day, sizes), without_wind=backup,
        **limits.kwargs(x.before[:, SHED]),
    )  # fmt: skip


def _score(change: np.ndarray, hours: np.ndarray, spare_oil: bool = True) -> dict[str, float]:
    return flex.score(
        change, oil=hours[:, OIL], coal=hours[:, COAL], gas=hours[:, GAS],
        shed=hours[:, SHED], fuel=fuel(), spare_oil=spare_oil,
    )  # fmt: skip


def _savings(
    change: np.ndarray, hours: np.ndarray, sea_mw: np.ndarray | None = None
) -> dict[str, Any]:
    usage = hours.sum(axis=1)
    after = usage + change
    evening = list(EVENING)
    out: dict[str, Any] = _score(change, hours)
    # A kWh that was cut off is worth at least what it costs to make it with oil.
    out["valueBdt"] = out["fuelSavedBdt"] + out["outageAvoidedMwh"] * 1000 * fuel().oil_bdt
    out.update(
        peakBeforeMw=float(usage.max()),
        peakAfterMw=float(after.max()),
        peakCutMw=float(usage.max() - after.max()),
        eveningCutMw=float(-change[evening].mean()),
        oilBurntMwh=float(hours[:, OIL].sum()),
        outageMwh=float(hours[:, SHED].sum()),
    )
    if sea_mw is not None:
        both = _score(change - sea_mw, hours)
        both["valueBdt"] = both["fuelSavedBdt"] + both["outageAvoidedMwh"] * 1000 * fuel().oil_bdt
        both["peakCutMw"] = float(usage.max() - (after - sea_mw).max())
        out["total"] = both  # moved use and new wind together
        keys = ("fuelSavedBdt", "co2AvoidedT", "outageAvoidedMwh", "valueBdt")
        alone = _score(-sea_mw, hours)
        alone["valueBdt"] = (
            alone["fuelSavedBdt"] + alone["outageAvoidedMwh"] * 1000 * fuel().oil_bdt
        )
        # Wind comes first, as in the year test. The plan gets only what it adds to that.
        out["wind"] = {"energyMwh": float(sea_mw.sum())} | {k: alone[k] for k in keys}
        out["planAdds"] = {k: both[k] - alone[k] for k in keys}
    return out


def _round(values: Any, digits: int = 0) -> list[float]:
    return [round(float(v), digits) if digits else round(float(v)) for v in values]


def build_plan(
    x: DayInput,
    sizes: dict[str, float],
    wind_mw: float,
    limits: Limits = NO_LIMITS,
    data_checked: bool = False,
) -> dict[str, Any]:
    """`data_checked`: a person looked at yesterday's strange data and accepts it."""
    expected = forecast(x)
    plan = _plan(x, expected, sizes, wind_mw, limits)
    if plan.problems:  # never show a plan that breaks a rule
        raise AppError(
            "No safe plan was found for these inputs.", code="PLAN_NOT_SAFE", status_code=422,
            details={"problems": plan.problems},
        )  # fmt: skip
    trust = data_check(x)
    band = model()["band"]
    names = {i["key"]: i for i in assumptions()["loads"]}
    loads = flex_loads(x.day, sizes)
    reference = x.actual if x.actual is not None else x.before
    sea = None
    if wind_mw > 0:  # a day that is not over yet is scored on its wind forecast
        blown = x.sea_real if x.sea_real is not None and x.actual is not None else x.sea_forecast
        sea = wind_mw * blown
    saved = _savings(plan.change, reference, sea)
    out: dict[str, Any] = {
        "day": x.day.isoformat(),
        "isReplay": x.actual is not None,
        "usage": None if x.actual is None else _round(x.actual.sum(axis=1)),
        "oil": _round(reference[:, OIL]),
        "shed": _round(reference[:, SHED]),
        "forecast": _round(expected),
        "forecastLow": _round(expected * (1 + np.array(band["low"]))),
        "forecastHigh": _round(expected * (1 + np.array(band["high"]))),
        "change": _round(plan.change),
        "planned": _round(expected + plan.change),
        "loads": [
            {
                "key": load.key,
                "name": names[load.key]["name"],
                "usual": _round(load.usual),
                "planned": _round(plan.loads[load.key]),
                "allowedHours": names[load.key]["allowedHours"],
            }
            for load in loads
        ],
        "shareUsed": round(plan.share_used, 3),
        "held": plan.held,
        "checks": SAFETY_CHECKS
        + ([WIND_CHECK] if wind_mw > 0 else [])
        + ([BLOCKED_CHECK] if limits.blocked_hours else [])
        + ([CAREFUL_CHECK] if limits.careful else []),
        "dataCheck": trust,
        "needsPerson": not trust["ok"] and not data_checked,
        "limits": {
            "maxAddedMw": limits.max_added_mw,
            "blockedHours": sorted(set(limits.blocked_hours)),
            "careful": limits.careful,
        },
        "validUntil": f"{x.day + timedelta(days=1)}T00:00:00+06:00",  # nobody may use an old plan
        "savings": {
            k: ({a: round(b, 1) for a, b in v.items()} if isinstance(v, dict) else round(v, 1))
            for k, v in saved.items()
        },
        "windMw": wind_mw,
        "seaForecast": None if wind_mw <= 0 else _round(wind_mw * x.sea_forecast),
        "seaReal": None if wind_mw <= 0 or x.actual is None else _round(wind_mw * x.sea_real),
    }
    if x.actual is not None:
        real = x.actual.sum(axis=1)
        out["forecastErrorPct"] = round(float(100 * np.mean(np.abs(expected - real) / real)), 2)
    out["planId"] = plan_id(out)
    # Not a rule that fails, but the control room must know it: use added in hours with cuts.
    risky = np.where(x.before[:, SHED] > 0, plan.change, 0.0)
    out["addedInCutHoursMw"] = round(max(0.0, float(risky.max())))
    # Not signed and not given out until a person has looked at the strange data.
    out["signature"] = None if out["needsPerson"] else sign(out)
    return out


def _whole(value: Any) -> Any:
    """1.0 and 1 are the same number: a browser drops the ".0" when it saves a plan."""
    if isinstance(value, dict):
        return {k: _whole(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_whole(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _plan_text(plan: dict[str, Any]) -> bytes:
    apart = (
        "planId",
        "signature",
        "usageSoFar",
        "yesterday",
        "readAt",
        "addedInCutHoursMw",
        "filledHours",
    )
    body = _whole({k: v for k, v in plan.items() if k not in apart})
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def plan_id(plan: dict[str, Any]) -> str:
    """Same inputs, same plan, same id: anyone can run it again and compare."""
    return hashlib.sha256(_plan_text(plan)).hexdigest()[:16]


def sign(plan: dict[str, Any]) -> str:
    """Only this server can make it, so a control room can see if a plan was changed on the way."""
    secret = get_settings().jwt_secret.get_secret_value().encode()
    key = hmac.new(secret, b"aeolus demand plan v1", hashlib.sha256).digest()
    return hmac.new(key, _plan_text(plan), hashlib.sha256).hexdigest()


def is_genuine(plan: dict[str, Any]) -> bool:
    given = plan.get("signature")
    return isinstance(given, str) and hmac.compare_digest(
        given.encode(errors="replace"), sign(plan).encode()
    )


def is_expired(plan: dict[str, Any], now: datetime | None = None) -> bool:
    try:
        return datetime.fromisoformat(plan["validUntil"]) <= (now or datetime.now(UTC))
    except (KeyError, TypeError, ValueError):
        return True


SAFETY_CHECKS = [
    "Every load still gets its full daily energy",
    "No group gets extra power outside its hours or above its limit",
    "The plan makes no new, higher peak",
    "No hourly change is steeper than the grid already has that day",
    "The load added in one hour stays under the set limit",
]
WIND_CHECK = "If every new wind farm stops, the plan still makes no higher peak"
BLOCKED_CHECK = "No load is added in the hours the operator has blocked"
CAREFUL_CHECK = "No load is added in the hours that had power cuts the day before"


def replay(
    day: date,
    sizes: dict[str, float],
    wind_mw: float,
    limits: Limits = NO_LIMITS,
    data_checked: bool = False,
) -> dict[str, Any]:
    return build_plan(saved_day(day), sizes, wind_mw, limits, data_checked)


# --- proof: every complete day of the test year -----------------------------------------------


RULE_HOURS = (23, 0, 1, 2, 3, 4, 5, 6)


BETTER_RULE = ((*EVENING, 23, 0), tuple(range(2, 10)))  # chosen afterwards, with the year known


def _rule_of_thumb(
    loads: list[flex.FlexLoad],
    leave: tuple[int, ...] = tuple(EVENING),
    use: tuple[int, ...] = RULE_HOURS,
) -> np.ndarray:
    """Today's method: one fixed appeal, "avoid 5 pm to 11 pm, use 11 pm to 7 am"."""
    change = np.zeros(24)
    night = np.isin(np.arange(24), use)
    for x in loads:
        to = x.allowed & night
        moved = np.where(np.isin(np.arange(24), leave), x.usual, 0.0)
        room = np.where(to, np.maximum(x.limit_mw - x.usual, 0), 0.0)
        amount = min(moved.sum(), room.sum())
        if amount > 0:
            change += room / room.sum() * amount - moved / moved.sum() * amount
    return change


def _timetables(
    log: Log, sizes: dict[str, float], known: bool, careful: bool = False
) -> dict[int, np.ndarray]:
    """One fixed timetable for each month of 2026, made by the same planner from average days.

    `known=False` uses the days of the month before, as a real office could. `known=True` uses
    the month itself, which nobody can know in advance: the best that a timetable can do.
    `careful` adds nothing in hours with power cuts on more than half of those days."""
    net = log.demand() - log.hours[:, :, SOLAR] - log.hours[:, :, WIND]
    when = [log.start + timedelta(days=i) for i in range(len(net))]
    out = {}
    for month in range(1, 13):
        first = date(2026, month, 1)
        source = first if known else first - timedelta(days=1)
        ids = [
            i for i, t in enumerate(when)
            if log.complete[i] and (t.year, t.month) == (source.year, source.month)
        ]  # fmt: skip
        plan = flex.optimise(
            net[ids].mean(axis=0), flex_loads(first, sizes),
            max_added_mw=assumptions()["maxAddedMw"]["value"],
            blocked=(log.hours[ids][:, :, SHED] > 0).mean(axis=0) > 0.5 if careful else None,
        )  # fmt: skip
        if plan.problems:
            raise RuntimeError(f"unsafe timetable for {first}: {plan.problems}")
        out[month] = plan.change
    return out


STOP_GAP, STOP_HOURS = 0.08, 2  # a trial, not used by the planner


def _stopped_early(change: np.ndarray, off: np.ndarray) -> tuple[np.ndarray, bool]:
    """A stop during the day: two hours in a row 8 % away from the forecast, and an hour later the
    rest of the plan is dropped."""
    row = 0
    for h in range(23):
        row = row + 1 if abs(off[h]) > STOP_GAP else 0
        if row == STOP_HOURS:
            return np.where(np.arange(24) >= h + 2, 0.0, change), True
    return change, False


def _other_groups(x: DayInput, expected: np.ndarray) -> dict[str, np.ndarray]:
    """The same day if our guesses about the groups are wrong: their size, or their usual hours."""
    assert x.actual is not None
    cap = assumptions()["maxAddedMw"]["value"]
    net = expected - x.before[:, SOLAR] - x.before[:, WIND]
    usual = flex_loads(x.day, {})
    scaled = {
        name: flex_loads(x.day, {i["key"]: i["mw"] * k for i in assumptions()["loads"]})
        for name, k in (("half", 0.5), ("double", 2.0))
    }
    flat = [flex.FlexLoad(g.key, np.full(24, g.usual.mean()), g.allowed, g.limit_mw) for g in usual]
    return {
        k: flex.optimise(net, v, max_added_mw=cap).change
        for k, v in (scaled | {"flat": flat}).items()
    }


def _economics(s: dict[str, float], days_run: int, sizes: dict[str, float]) -> dict[str, Any]:
    """Simple payback of the whole programme for the country, before any payment to users."""
    p, f = assumptions()["programme"], assumptions()["fuel"]
    enabled_kw = 1000 * sum(float(sizes.get(x["key"], x["mw"])) for x in assumptions()["loads"])
    rate, year = p["bdtPerUsd"]["value"], 365 / days_run
    run = enabled_kw * p["runUsdPerKwYear"]["value"] * rate
    value = s["valueBdt"] * year
    # If the gas for the moved load had to be imported at today's price instead.
    dear_gas = max(s["gasAddedMwh"], 0) * 1000 * year
    dear_gas *= f["importedGasBdtPerKwh"]["value"] - f["gasBdtPerKwh"]["value"]

    def years(cost_usd: float, worth: float) -> float | None:
        left = worth - run
        return round(enabled_kw * cost_usd * rate / left, 1) if left > 0 else None

    cost = p["enableUsdPerKw"]
    # What could be paid to users for each kWh they move, if ten years are enough to pay back.
    ten = value - run - enabled_kw * cost["value"] * rate / 10
    return {
        "roomForUsersBdtPerKwh": round(ten / (s["movedMwh"] * 1000 * year), 2),
        "enabledMw": round(enabled_kw / 1000),
        "setupBdt": round(enabled_kw * cost["value"] * rate),
        "runBdtPerYear": round(run),
        "valueBdtPerYear": round(value),
        "valueLowBdtPerYear": round(value - dear_gas),
        "paybackYears": years(cost["value"], value),
        "paybackLowYears": years(cost["low"], value),
        "paybackHighYears": years(cost["high"], value - dear_gas),
    }


def facts() -> dict[str, Any]:
    """Published facts for the pitch, with the two prices a charging station pays."""
    a = assumptions()
    price = next(c for c in a["tariffs"]["classes"] if c["key"] == "charging")
    return {**a["facts"], "eveningTk": price["peak"], "otherTk": price["offPeak"]}


@lru_cache
def year_picture() -> dict[str, Any]:
    """What the grid log says about 2026: fuels, power cuts by day, highest hour by month."""
    log = saved_log()
    first = (date(2026, 1, 1) - log.start).days
    ok = [i for i in range(first, len(log.hours)) if log.complete[i]]
    hours = log.hours[ok]
    made = {c: float(hours[:, :, k].sum()) for k, c in enumerate(FUELS)}
    months = [(log.start + timedelta(days=i)).month for i in ok]
    peaks = hours.sum(axis=2).max(axis=1)
    return {
        "perThousand": {c: round(1000 * v / sum(made.values()), 2) for c, v in made.items()},
        # GWh cut off on each day of the year; None where the log has gaps
        "cutGwh": [
            round(float(log.hours[i, :, SHED].sum()) / 1000, 2) if log.complete[i] else None
            for i in range(first, len(log.hours))
        ],
        "monthPeakMw": [
            round(max((p for p, m in zip(peaks, months, strict=True) if m == k), default=0))
            for k in range(1, 13)
        ],
    }


def backtest(sizes: dict[str, float] | None = None) -> dict[str, Any]:
    log = saved_log()
    first = max(8, (date(2026, 1, 1) - log.start).days)
    rows: list[dict[str, Any]] = []
    totals: dict[str, dict[str, float]] = {}
    errors, simple, weekly = [], [], []
    ahead = _timetables(log, sizes or {}, known=False)
    after = _timetables(log, sizes or {}, known=True)
    groups: dict[str, list[tuple[float, float]]] = {}
    real_day = {"higherPeak": 0, "steeper": 0}  # the plan met these rules on the forecast only
    stopped = {"days": 0, "higherPeak": 0, "steeper": 0}
    stopped_cut: list[float] = []
    better, share = 0, []  # days on which the plan beats the fixed rule; cut as part of the peak
    for i in range(first, len(log.hours)):
        if not log.complete[i]:
            continue
        x = saved_day(log.start + timedelta(days=i))
        assert x.actual is not None
        expected, real = forecast(x), x.actual.sum(axis=1)
        errors.append(np.abs(expected - real) / real)
        simple.append(np.abs(x.lags[-1] - real) / real)
        weekly.append(np.abs(x.lags.mean(axis=0) - real) / real)
        loads = flex_loads(x.day, sizes or {})
        ours = _plan(x, expected, sizes or {}, 0.0)
        if ours.problems:
            raise RuntimeError(f"unsafe plan on {x.day}: {ours.problems}")
        known = flex.optimise(
            real - x.actual[:, SOLAR] - x.actual[:, WIND], loads,
            max_added_mw=assumptions()["maxAddedMw"]["value"],
        )  # fmt: skip
        # The same planner without AI: it expects yesterday again, or the average of the last week.
        plain = {
            "yesterday": _plan(x, x.lags[-1], sizes or {}, 0.0),
            "week": _plan(x, x.lags.mean(axis=0), sizes or {}, 0.0),
        }
        cuts = {}
        for name, change in (
            ("plan", ours.change), ("rule", _rule_of_thumb(loads)),
            ("betterRule", _rule_of_thumb(loads, *BETTER_RULE)),
            ("perfect", known.change),
            *((k, v.change) for k, v in plain.items()),
            ("timetable", ahead[x.day.month]), ("bestTimetable", after[x.day.month]),
        ):  # fmt: skip
            s = _savings(change, x.actual)
            cuts[name] = s["peakCutMw"]
            sums = totals.setdefault(name, {})
            for k, v in s.items():
                sums[k] = sums.get(k, 0.0) + v
            if name == "plan":
                rows.append(
                    {
                        "day": x.day.isoformat(),
                        "peakCutMw": round(s["peakCutMw"]),
                        "eveningCutMw": round(s["eveningCutMw"]),
                        "fuelSavedBdt": round(s["fuelSavedBdt"]),
                        "outageMwh": round(s["outageMwh"]),
                    }
                )
            sums["worsePeakDays"] = sums.get("worsePeakDays", 0) + (s["peakCutMw"] < -1)
        for name, change in _other_groups(x, expected).items():
            s = _savings(change, x.actual)
            groups.setdefault(name, []).append((s["peakCutMw"], s["outageAvoidedMwh"]))
        after_plan = real + ours.change
        real_day["higherPeak"] += bool(after_plan.max() > real.max() + 1)
        early, was = _stopped_early(ours.change, real / expected - 1)
        with_stop = real + early
        stopped["days"] += was
        stopped["higherPeak"] += bool(with_stop.max() > real.max() + 1)
        stopped["steeper"] += bool(
            np.abs(np.diff(with_stop)).max() > np.abs(np.diff(real)).max() + 1
        )
        stopped_cut.append(float(real.max() - with_stop.max()))
        real_day["steeper"] += bool(
            np.abs(np.diff(after_plan)).max() > np.abs(np.diff(real)).max() + 1
        )
        better += cuts["plan"] > cuts["rule"] + 1
        share.append(cuts["plan"] / real.max())
    n = len(rows)
    by_month = []
    for month in range(1, 13):
        cut = [r["peakCutMw"] for r in rows if int(r["day"][5:7]) == month]
        loads = flex_loads(date(2026, month, 1), sizes or {})
        mw = sum(x.usual.max() for x in loads)
        by_month.append(
            {"month": month, "canMoveMw": round(mw), "peakCutMw": round(sum(cut) / len(cut))}
        )
    real_days = log.hours[first:][log.complete[first:]]
    return {
        "days": n,
        "from": rows[0]["day"],
        "to": rows[-1]["day"],
        "cutDays": int((real_days[:, :, SHED].sum(axis=1) > 0).sum()),
        "bigCutDays": int((real_days[:, :, SHED].sum(axis=1) >= 1000).sum()),
        "forecastMapePct": round(float(100 * np.mean(errors)), 2),
        "yesterdayMapePct": round(float(100 * np.mean(simple)), 2),
        "weekMapePct": round(float(100 * np.mean(weekly)), 2),
        "betterThanRuleDays": better,
        "peakCutPct": round(float(100 * np.mean(share)), 1),
        "methods": {
            name: {
                "peakCutMw": round(s["peakCutMw"] / n),
                "eveningCutMw": round(s["eveningCutMw"] / n),
                "worsePeakDays": int(s["worsePeakDays"]),
                "movedMwhPerDay": round(s["movedMwh"] / n),
                "oilAvoidedGwh": round(s["oilAvoidedMwh"] / 1000, 1),
                "oilAvoidedPct": round(100 * s["oilAvoidedMwh"] / s["oilBurntMwh"], 1),
                "outageAvoidedGwh": round(s["outageAvoidedMwh"] / 1000, 1),
                "outageGwh": round(s["outageMwh"] / 1000, 1),
                "fuelSavedBdt": round(s["fuelSavedBdt"]),
                "co2AvoidedT": round(s["co2AvoidedT"]),
                "valueBdt": round(s["valueBdt"]),
                "gasAddedGwh": round(s["gasAddedMwh"] / 1000, 1),
            }
            for name, s in totals.items()
        },
        "realDay": real_day,
        # the same days if a control room stopped a plan when use and forecast part (a trial)
        "stopDuringDay": stopped | {"peakCutMw": round(float(np.mean(stopped_cut)))},
        "otherGroups": {
            k: {
                "peakCutMw": round(sum(a for a, _ in v) / n),
                "outageAvoidedGwh": round(sum(b for _, b in v) / 1000, 1),
            }
            for k, v in groups.items()
        },
        "months": by_month,
        "economics": _economics(totals["plan"], n, sizes or {}),
        "daily": rows,
        "profile": {
            "usage": _round(real_days.sum(axis=2).mean(axis=0)),
            "oil": _round(real_days[:, :, OIL].mean(axis=0)),
            "shed": _round(real_days[:, :, SHED].mean(axis=0)),
        },
    }  # fmt: skip


_backtest_lock = threading.Lock()


@lru_cache
def default_backtest() -> dict[str, Any]:
    """The saved result of `backtest()`. A test recomputes it, so it cannot drift from the code."""
    return json.loads((DATA / "demand_backtest.json").read_text(encoding="utf-8"))


def days() -> dict[str, Any]:
    log = saved_log()
    usable = [
        (log.start + timedelta(days=i)).isoformat()
        for i in range(8, len(log.hours))
        if log.complete[i] and (log.start + timedelta(days=i)).isoformat() in sea_wind()
    ]
    return {"days": usable, "suggested": assumptions()["suggestedDays"]}


# --- the newest days, read live ----------------------------------------------------------------


class _Table(HTMLParser):
    """Rows of the public page. Load shedding sits in HTML comments between the visible cells."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[list[str], list[str]]] = []
        self._cells: list[str] | None = None
        self._hidden: list[str] = []
        self._text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "tr":
            self._cells, self._hidden = [], []
        elif tag == "td" and self._cells is not None:
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._text is not None and self._cells is not None:
            self._cells.append("".join(self._text).strip())
            self._text = None
        elif tag == "tr" and self._cells:
            self.rows.append((self._cells, self._hidden))
            self._cells = None

    def handle_data(self, data: str) -> None:
        if self._text is not None:
            self._text.append(data)

    def handle_comment(self, data: str) -> None:
        inner = _Table()
        inner.feed(f"<tr>{data}</tr>")
        for cells, _ in inner.rows:
            self._hidden.extend(c for c in cells if c)


def _number(text: str) -> float:
    return float(text.replace(",", "")) if text else 0.0


def parse_page(html: str) -> dict[datetime, list[float]]:
    """{time: 9 values as in the saved log}. A row that does not add up is left out."""
    table = _Table()
    table.feed(html)
    out: dict[datetime, list[float]] = {}
    for cells, hidden in table.rows:
        try:
            when = datetime.strptime(f"{cells[0]} {cells[1]}", "%d-%m-%Y %H:%M:%S")
            total, *parts = (_number(c) for c in cells[2:14])
            shed = _number(hidden[-1]) if len(hidden) >= 2 else 0.0
        except (ValueError, IndexError):
            continue
        if len(parts) != 11 or abs(sum(parts) - total) > 0.05 * total or not 5000 < total < 18500:
            continue
        if when.minute == 0 and 0 <= shed <= 5000:
            out[when] = [*parts[:7], sum(parts[7:]), shed]
    return out


def _tls() -> ssl.SSLContext:
    """Full certificate checks. The operator's server forgets to send its intermediate
    certificate, so that (public) one is supplied here; it must still lead to a trusted root."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.load_verify_locations(DATA / "grid_log_ca.pem")
    return context


def _fetch_live(now: datetime) -> dict[str, Any]:
    url = assumptions()["gridLogUrl"]
    seen: dict[datetime, list[float]] = {}
    agent = {"User-Agent": "Mozilla/5.0 (compatible; research reader)"}
    with httpx.Client(timeout=8.0, headers=agent, verify=_tls()) as c:
        for page in range(1, LIVE_PAGES + 1):
            r = c.get(url, params={"page": page})
            r.raise_for_status()
            for when, values in parse_page(r.text).items():
                seen.setdefault(when, values)
        cities = assumptions()["cities"]
        r = c.get(
            get_settings().open_meteo_base_url,
            params={
                "latitude": ",".join(str(x["lat"]) for x in cities),
                "longitude": ",".join(str(x["lon"]) for x in cities),
                "hourly": "temperature_2m",
                "past_days": 2,
                "forecast_days": 2,
                "timezone": "Asia/Dhaka",
            },
        )
        r.raise_for_status()
        weather = r.json()
        sea = _live_sea_wind(c)
    by_day: dict[str, list[Any]] = {}
    for when, values in seen.items():
        by_day.setdefault(when.date().isoformat(), [None] * 24)[when.hour] = values
    temperature: dict[str, list[float]] = {}
    for city, share in zip(weather, (x["share"] for x in cities), strict=True):
        for t, v in zip(city["hourly"]["time"], city["hourly"]["temperature_2m"], strict=True):
            row = temperature.setdefault(t[:10], [0.0] * 24)
            row[int(t[11:13])] += share * float(v)
    return {"readAt": now.isoformat(), "days": by_day, "temperature": temperature, "sea": sea}


def _live_sea_wind(c: httpx.Client) -> dict[str, list[float]]:
    """{day: 24 shares of full power} for the ten best sea places. Empty when it cannot be read."""
    atlas = json.loads(atlas_service.atlas_json())
    places = atlas["order"][:10]
    curve = GENERIC_SEA_CURVE
    try:
        r = c.get(
            get_settings().open_meteo_base_url,
            params={
                "latitude": ",".join(str(atlas["lat"][i]) for i in places),
                "longitude": ",".join(str(atlas["lon"][i]) for i in places),
                "hourly": "wind_speed_80m,wind_speed_120m",
                "forecast_days": 2,
                "wind_speed_unit": "ms",
                "timezone": "Asia/Dhaka",
            },
        )
        r.raise_for_status()
        out: dict[str, list[float]] = {}
        for place in r.json():
            h = place["hourly"]
            for t, a, b in zip(h["time"], h["wind_speed_80m"], h["wind_speed_120m"], strict=True):
                row = out.setdefault(t[:10], [0.0] * 24)
                # 100 m lies almost half way between the two on the usual wind profile
                row[int(t[11:13])] += (
                    sea_share() * power.power_kw(curve, 0.45 * a + 0.55 * b) / 6200 / len(places)
                )
        return out
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("live sea wind not available", extra={"error": str(exc)[:200]})
        return {}


def _live() -> dict[str, Any] | None:
    """The newest days, at most an hour old. None when the source cannot be reached."""
    try:
        store = redis.Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=1, socket_timeout=2
        )
        cached = store.get(LIVE_KEY)
        if cached:
            return json.loads(cached) or None
        # One reader at a time; the others wait for what it finds.
        if not store.set(LIVE_KEY + ":lock", "1", nx=True, ex=60):
            for _ in range(LIVE_WAIT * 4):
                time.sleep(0.25)
                cached = store.get(LIVE_KEY)
                if cached:
                    return json.loads(cached) or None
            return None
    except redis.RedisError:
        return None  # without a cache every visitor would load the operator's site
    try:
        fresh = _fetch_live(datetime.now(UTC))
        store.set(LIVE_KEY, json.dumps(fresh), ex=LIVE_TTL)
        return fresh
    except (httpx.HTTPError, ValueError, KeyError, TypeError, redis.RedisError) as exc:
        logger.warning("live grid log not available", extra={"error": str(exc)[:200]})
        with contextlib.suppress(redis.RedisError):
            store.set(LIVE_KEY, "null", ex=LIVE_RETRY)
        return None
    finally:
        with contextlib.suppress(redis.RedisError):
            store.delete(LIVE_KEY + ":lock")


def _complete(day: list[Any] | None) -> np.ndarray | None:
    """A day with at most 3 missing hours, the gaps filled with a straight line."""
    if day is None:
        return None
    have = [h for h, v in enumerate(day) if v is not None]
    if len(have) < 21 or 23 not in have:
        return None
    table = np.array([day[h] for h in have], float)
    return np.column_stack([np.interp(range(24), have, table[:, c]) for c in range(9)])


def live_log() -> dict[str, Any] | None:
    return _live()


def whole_day(day: list[Any] | None) -> np.ndarray | None:
    return _complete(day)


def measured_day(day: date, live: dict[str, Any]) -> np.ndarray | None:
    """24 x 9 as measured: from the live page, else from the saved log. None = a gap."""
    hours, log = _complete(live["days"].get(day.isoformat())), saved_log()
    if hours is None and log.start <= day <= log.last and log.complete[log.index(day)]:
        hours = log.hours[log.index(day)]
    return hours


def evening_input(
    today: date, hours: list[Any], tomorrow: date, live: dict[str, Any]
) -> DayInput | None:
    """What is known before `today` is over: its open hours are the model's guess. None = a gap."""
    before = []
    for back in range(7, 0, -1):
        day = measured_day(today - timedelta(days=back), live)
        if day is None:
            return None
        before.append(day)
    found = [live["temperature"].get((tomorrow - timedelta(days=k)).isoformat()) for k in (2, 1, 0)]
    if any(t is None for t in found):
        return None
    temps, lags = [np.array(t) for t in found], np.array([b.sum(axis=1) for b in before])
    guess = expect(today, lags, temps[0], temps[1])
    recent = [h for h, v in enumerate(hours) if v is not None][-4:]
    level = sum(sum(hours[h]) for h in recent) / float(guess[recent].sum())
    # An open hour keeps the mix of power plants of the day before and gets the expected total.
    full = np.array(
        [
            hours[h] if hours[h] is not None else before[-1][h] * guess[h] * level / lags[-1][h]
            for h in range(24)
        ],
        float,
    )
    sea = (live.get("sea") or {}).get(tomorrow.isoformat())
    return DayInput(
        tomorrow, np.vstack([lags[1:], full.sum(axis=1)]), full, temps[1], temps[2], None, guess,
        None, None if sea is None else np.array(sea),
    )  # fmt: skip


def open_hours(day: date, live: dict[str, Any]) -> int:
    """Hours of that day that the operator has not published yet. Its log runs a few hours late."""
    if measured_day(day, live) is not None:
        return 0
    return sum(v is None for v in live["days"].get(day.isoformat()) or [None] * 24)


def today_input() -> tuple[DayInput, str] | None:
    """Everything needed to plan today, and when the grid log was read. None = not available."""
    live = _live()
    if live is None:
        return None
    today = datetime.now(DHAKA).date()
    last = today - timedelta(days=1)
    if 0 < open_hours(last, live) <= 24 - EVENING_KNOWN:  # shortly after midnight
        early = evening_input(last, live["days"][last.isoformat()], today, live)
        return None if early is None else (early, live["readAt"])
    days_before = []
    for back in range(8, 0, -1):
        hours = measured_day(today - timedelta(days=back), live)
        if hours is None and back < 8:
            return None
        days_before.append(hours)
    eighth, days_before = days_before[0], days_before[1:]
    temps = live["temperature"]
    t0, t1 = temps.get((today - timedelta(days=1)).isoformat()), temps.get(today.isoformat())
    if t0 is None or t1 is None:
        return None
    yesterday = today - timedelta(days=1)
    t2 = temps.get((today - timedelta(days=2)).isoformat())
    expected = None
    if eighth is not None and t2 is not None:
        lags = np.array([d.sum(axis=1) for d in [eighth, *days_before[:-1]]])
        expected = expect(yesterday, lags, np.array(t2), np.array(t0))
    sea = (live.get("sea") or {}).get(today.isoformat())
    return (
        DayInput(
            today, np.array([d.sum(axis=1) for d in days_before]), days_before[-1],
            np.array(t0), np.array(t1), None, expected, None,
            None if sea is None else np.array(sea),
        ),
        live["readAt"],
    )  # fmt: skip


def today_plan(
    sizes: dict[str, float], wind_mw: float, limits: Limits = NO_LIMITS, data_checked: bool = False
) -> dict[str, Any]:
    found = today_input()
    if found is None:
        raise AppError(
            "The grid operator's live log cannot be read right now. Pick a day of 2026 instead.",
            code="LIVE_LOG_UNAVAILABLE",
            status_code=503,
        )
    x, read_at = found
    out = build_plan(x, sizes, wind_mw, limits, data_checked)
    live = _live()
    hours = (live or {}).get("days", {}).get(x.day.isoformat())
    out["openHours"] = 0 if live is None else open_hours(x.day - timedelta(days=1), live)
    if hours:  # what has been measured so far today, to compare with the forecast
        out["usageSoFar"] = [None if h is None else round(sum(h)) for h in hours]
    known = (live or {}).get("days", {}).get((x.day - timedelta(days=1)).isoformat())
    if known:  # yesterday as measured, for the hours before today's first reading
        out["yesterday"] = [None if h is None else round(sum(h)) for h in known]
    week = [(x.day - timedelta(days=k)).isoformat() for k in range(1, 8)]
    days = (live or {}).get("days", {})
    # single hours that the operator left out in a finished day; a straight line stands there
    out["filledHours"] = sum(
        v is None for k in week if _complete(days.get(k)) is not None for v in days[k]
    )
    out["readAt"] = read_at
    return out
