"""The demand planner for one site: read its meter file, test the forecast on its own past, plan.

Nothing is stored: the file is read, answered and forgotten. The owner decides about their own
machines; AEOLUS switches nothing.
"""

import csv
import json
import math
import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from app.core.errors import AppError
from app.physics import meter as m
from app.services import demand_service

DATA = Path(__file__).resolve().parents[1] / "data"
MIN_DAYS = m.HISTORY + m.WARM_UP
MAX_DAYS = 365
MAX_LINES = 40_000
MAX_KW = 100_000
DEAR = np.isin(np.arange(24), range(17, 23))  # 5 pm to 11 pm, BERC order of June 2026
# Midnight to 3 am had the most power cuts of 2026, and at 11 pm the country still needs much.
FULL = np.isin(np.arange(24), (23, 0, 1, 2))
MONTH = 365 / 12
FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%d/%m/%Y %H:%M",
    "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d.%m.%Y %H:%M",
)  # fmt: skip
EXAMPLES = {
    "business": "A business in Portugal",
    "steel": "A small steel factory in Gwangyang, Korea",
}
NAMES = {
    "ai": "AI, taught on other sites",
    "yesterday": "Same as yesterday",
    "week": "Same day last week",
    "fourWeeks": "Average of the last 4 same weekdays",
    "sevenDays": "Average of the last 7 days",
}
QUIET = "Nothing is added in the high-price hours, or when the site is usually quiet"
ANY_HOUR = "Nothing is added in the high-price hours"
CHECKS = [
    "The day's work is all done, only at other hours",
    QUIET,
    "Nothing is added from 11 pm to 3 am, when the country is short of power",
    "No more is moved than you said can move",
    "Never above your own highest hour of the last 4 weeks",
]


class MeterFileError(AppError):
    status_code = 422
    code = "METER_FILE"


@lru_cache
def model() -> dict[str, Any]:
    raw = json.loads((DATA / "meter_model.json").read_text(encoding="utf-8"))
    return raw | {
        k: np.asarray(raw[k]) for k in ("feature", "at", "left", "right", "value", "root")
    }


@lru_cache
def example(key: str = "steel") -> tuple[date, np.ndarray]:
    raw = json.loads((DATA / "example_meter.json").read_text(encoding="utf-8"))[key]
    return date.fromisoformat(raw["start"]), np.array(raw["kwh"], float)


def example_csv() -> str:
    start, use = example()
    first = datetime.combine(start, datetime.min.time())
    rows = (f"{first + timedelta(hours=h)},{v}" for h, v in enumerate(use.ravel()[: 24 * 120]))
    return "time,kwh\n" + "\n".join(rows) + "\n"


# --- the file ------------------------------------------------------------------------------


def _number(text: str) -> float | None:
    text = text.strip()
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+", text):
        raise MeterFileError(f"We cannot be sure what {text} means. Write numbers like 1234.5.")
    if "," in text and "." in text:  # 1,234.50 or 1.234,50: the last sign is the decimal one
        text = text.replace("," if text.rfind(",") < text.rfind(".") else ".", "")
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _format(texts: list[str]) -> str:
    """The date format that fits all sample rows and never goes back in time."""
    for f in FORMATS:
        try:
            times = [datetime.strptime(t, f) for t in texts]
        except ValueError:
            continue
        if all(a <= b for a, b in zip(times, times[1:], strict=False)):
            return f
    raise MeterFileError(
        "We cannot read the times. Use rows like 2026-12-01 14:00,125.5 in order of time."
    )


def read(text: str, unit: str) -> tuple[date, np.ndarray, int]:
    """A meter file: one time and one value per row, every 15, 30 or 60 minutes.

    Returns the first day, kWh per day and hour, and how many missing hours were filled in.
    """
    lines = [x for x in text.lstrip("\ufeff").splitlines() if x.strip()]
    if len(lines) > MAX_LINES:
        raise MeterFileError("The file is too long. One year is enough.")
    if len(lines) < 24:
        raise MeterFileError("The file has too few rows.")
    split = max((";", "\t", ","), key=lambda s: lines[1].count(s))
    cells = [
        r[:2] if not any(x.strip() for x in r[2:]) else r
        for r in csv.reader(lines, delimiter=split)
    ]
    if len(cells[0]) < 2 or _number(cells[0][1]) is None:
        cells = cells[1:]  # a row with names
    if any(len(c) < 2 for c in cells):
        raise MeterFileError("Each row needs a time and a value.")
    if any(len(c) > 2 for c in cells):
        raise MeterFileError("Keep only two columns, time and value, and write 125.5, not 125,5.")
    stamps = [c[0].strip() for c in cells]
    values = [_number(c[1]) for c in cells]
    f = _format([*stamps[:: max(1, len(stamps) // 300)], stamps[-1]])
    try:
        times = [datetime.strptime(t, f) for t in stamps]
    except ValueError as e:
        raise MeterFileError("Some times in the file are written in another way.") from e
    steps = sorted(
        round((b - a).total_seconds() / 60) for a, b in zip(times, times[1:], strict=False)
    )
    step = steps[len(steps) // 2]
    if step not in (15, 30, 60):
        raise MeterFileError("We need a value every 15, 30 or 60 minutes.")
    if any(v is not None and v < 0 for v in values):
        raise MeterFileError("The file has values below zero. A meter for use has none.")
    known = [v for v in values if v is not None]
    if (
        known
        and known[-1] > known[0]
        and all(a <= b for a, b in zip(known, known[1:], strict=False))
    ):
        raise MeterFileError(
            "These values only go up, like the number on the meter itself. "
            "We need the use of each row: this value minus the one before."
        )
    first = times[0].hour * 60 + times[0].minute
    if first == step and (step < 60 or times[-1].hour * 60 + times[-1].minute == 0):
        times = [t - timedelta(minutes=step) for t in times]  # the times mark the end of each row
    if not 2000 <= times[0].year <= times[-1].year <= 2100:
        raise MeterFileError("The years in the file cannot be right.")
    start = times[0].date()
    hours = np.full(((times[-1].date() - start).days + 1) * 24, 0.0)
    if len(hours) > 24 * 800:
        raise MeterFileError("The times cover more than two years. One year is enough.")
    seen = np.zeros(len(hours))
    for t, v in zip(times, values, strict=True):
        i = (t.date() - start).days * 24 + t.hour
        if v is None or i < 0:
            continue
        hours[i] += v if unit == "kwh" else v * step / 60
        seen[i] += 1
    hours[seen != 60 // step] = np.nan
    return _whole_days(start, hours.reshape(-1, 24))


def _whole_days(start: date, use: np.ndarray) -> tuple[date, np.ndarray, int]:
    """Fills gaps of up to 3 hours, then keeps the last long enough run of days without a hole."""
    flat = use.ravel()
    hole = np.isnan(flat)
    if hole.all():
        raise MeterFileError("The file has no full hours.")
    edges = np.flatnonzero(np.diff(np.concatenate([[0], hole.astype(int), [0]])))
    good = np.flatnonzero(~hole)
    for a, b in zip(edges[::2], edges[1::2], strict=True):
        if b - a <= 3 and a > 0 and b < len(flat):
            flat[a:b] = np.interp(np.arange(a, b), good, flat[good])
    full = ~np.isnan(flat.reshape(-1, 24)).any(axis=1)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], full.astype(int), [0]])))
    runs = list(zip(edges[::2], edges[1::2], strict=True))  # first day and the day after the last
    long = [r for r in runs if r[1] - r[0] >= MIN_DAYS]
    if not long:
        raise MeterFileError(
            f"We need at least {MIN_DAYS} days in a row without a gap. "
            f"The longest part of the file has {max((b - a for a, b in runs), default=0)}."
        )
    first, end = (int(x) for x in long[-1])
    first = max(first, end - MAX_DAYS)
    out = flat.reshape(-1, 24)[first:end]
    filled = int(hole.reshape(-1, 24)[first:end].sum())
    if filled > 0.05 * out.size:
        raise MeterFileError(f"Too many hours are missing: {filled} of {out.size}.")
    if out.max() > MAX_KW or out.mean() <= 0:
        raise MeterFileError("The values do not look like one site. Check the unit.")
    return start + timedelta(days=first), out, filled


# --- the answer ----------------------------------------------------------------------------


def _strange(use: np.ndarray) -> list[str]:
    """Readings a person should look at before trusting the last plan."""
    found, past = [], use[-m.HISTORY - 1 : -1]
    if use[-1].max() > 1.5 * past.max():
        found.append("The last day has an hour far above the four weeks before it.")
    if use[-1].sum() < 0.1 * past.sum(axis=1).min():
        found.append("The last day is almost zero.")
    if (np.ptp(use[-1]) == 0) and np.ptp(past, axis=1).min() > 0:
        found.append("The meter shows the same value all day.")
    return found


def _whole(values: np.ndarray) -> list[float]:
    return [round(float(v), 1) for v in values]


def study(
    start: date,
    use: np.ndarray,
    *,
    share: float,
    tariff: str,
    any_hour: bool,
    day: date | None,
    name: str,
    filled: int = 0,
) -> dict[str, Any]:
    prices = demand_service.assumptions()["tariffs"]
    kind = next(x for x in prices["classes"] if x["key"] == tariff)
    price = np.where(DEAR, kind["peak"], kind["offPeak"])
    rules = m.Rules(share, DEAR, FULL, any_hour)
    made = m.forecasts(model(), use, start)
    real = use[m.HISTORY :]
    picks = m.best_so_far(made, real)
    year = m.replay(use, made, picks, price, rules)
    total = float(real.sum())
    if total <= 0:
        raise MeterFileError("After the first four weeks the meter shows no use at all.")
    n = len(real)
    missed = {w: 100 * float(np.abs(made[w][:n] - real).sum()) / total for w in m.WAYS}
    chosen = np.array([made[w][t] for t, w in enumerate(picks[:n])])

    first = start + timedelta(days=m.HISTORY)
    at = (day - first).days if day else _usual_day(real, year["changes"])
    if not 0 <= at < n:
        raise MeterFileError("That day is not in the tested part of the file.")
    past = use[at : at + m.HISTORY]

    def show(t: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
        before, expected = use[t : t + m.HISTORY], made[picks[t]][t]
        change = m.plan_day(expected, before, rules)
        broken = m.problems(change, expected, before, rules)
        return expected, np.zeros(24) if broken else change, broken

    expected, change, _ = show(at)
    next_expected, next_change, next_broken = show(n)
    warnings = _strange(use)
    saved, bill = year["saved"] / n * MONTH, year["bill"] / n * MONTH
    p = demand_service.assumptions()
    rate = p["programme"]["bdtPerUsd"]["value"]
    fee = next(x["usdPerMonth"] for x in p["business"]["plans"] if x["name"] == "Professional")
    setup = year["movedMostKw"] * p["programme"]["delhiUsdPerKw"]["value"] * rate
    left = saved - fee * rate
    return {
        "name": name,
        "from": first.isoformat(),
        "to": (first + timedelta(days=n - 1)).isoformat(),
        "days": n,
        "meanKw": round(float(use.mean()), 1),
        "highestKw": round(float(use.max()), 1),
        "sharePct": round(100 * share),
        "tariff": {"name": kind["name"], "offPeak": kind["offPeak"], "peak": kind["peak"]},
        "forecasts": [{"key": w, "name": NAMES[w], "missPct": round(missed[w], 1)} for w in m.WAYS],
        "chosenMissPct": round(100 * float(np.abs(chosen - real).sum()) / total, 1),
        "day": {
            "date": (first + timedelta(days=at)).isoformat(),
            "way": NAMES[picks[at]],
            "usage": _whole(real[at]),
            "forecast": _whole(expected),
            "change": _whole(change),
            "after": _whole(real[at] + year["changes"][at]),
            "limitKw": round(float(past.max()), 1),
            "savedBdt": round(-float((year["changes"][at] * price).sum())),
            "billBdt": round(float((real[at] * price).sum())),
        },
        "next": {
            "date": (first + timedelta(days=n)).isoformat(),
            "way": NAMES[picks[n]],
            "forecast": _whole(next_expected),
            "change": _whole(np.zeros(24) if warnings else next_change),
            "needsPerson": bool(warnings),
            "warnings": warnings,
        },
        "checks": []
        if next_broken
        else [ANY_HOUR if any_hour and c is QUIET else c for c in CHECKS],
        "filledHours": filled,
        "savings": {
            "billMonthBdt": round(bill),
            "savedMonthBdt": round(saved),
            "savedPct": round(100 * saved / bill, 2) if bill else 0.0,
            "movedMonthKwh": round(year["moved"] / n * MONTH),
            "daysPushedAboveLimit": year["daysAbove"],
            "feeMonthBdt": round(fee * rate),
            "leftMonthBdt": round(left),
            "setupBdt": round(setup),
            "paybackMonths": round(setup / left, 1) if left > 0 else None,
        },
    }


def _usual_day(real: np.ndarray, changes: np.ndarray) -> int:
    """A day near the end on which the plan moves about as much as on the middle working day."""
    moved = np.maximum(-changes, 0).sum(axis=1)
    busy = np.flatnonzero(moved > 0)
    if not len(busy):
        return len(real) - 1
    recent = busy[-20:]
    return int(recent[np.abs(moved[recent] - np.median(moved[busy])).argmin()])


def tested() -> dict[str, Any]:
    """How the site forecast did on real meters it had never seen."""
    return model()["tested"]
