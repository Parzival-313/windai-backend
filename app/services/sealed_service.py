"""Forecasts that were written down before the day, and then marked by the grid's own log.

Every other test here is a replay. This one cannot be tuned afterwards: in the evening `seal()`
writes the forecast and the plan for tomorrow into a file with a SHA-256 of its content, and never
opens it for writing again. The next day `record()` compares it with what the grid operator
measured. The time in the file is our own clock; the public code history shows when it was added.
"""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.services import demand_service as d

FOLDER = d.DATA / "sealed"
WIND_MW = 1000.0
FROM_HOUR = 17  # earlier than this too much of the day before is still open


def _digest(body: dict[str, Any]) -> str:
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def make(now: datetime) -> dict[str, Any]:
    """The forecast and the plan for tomorrow, from what can be known at `now`."""
    live, here = d.live_log(), now.astimezone(d.DHAKA)
    if live is None:
        raise AppError("The grid operator's live log cannot be read.", code="LIVE_LOG_UNAVAILABLE")
    today, tomorrow = here.date(), here.date() + timedelta(days=1)
    hours = live["days"].get(today.isoformat()) or [None] * 24
    if here.hour < FROM_HOUR or sum(v is not None for v in hours) < d.EVENING_KNOWN:
        raise AppError("Too early: too little of today is known.", code="TOO_EARLY")
    x = d.evening_input(today, hours, tomorrow, live)
    if x is None:
        raise AppError("The grid log has a gap in the last week.", code="LOG_GAP")
    wind = WIND_MW if x.sea_forecast is not None else 0.0
    plan = d.build_plan(x, {}, wind, data_checked=True)
    sealed = {
        "day": tomorrow.isoformat(),
        "madeAt": now.astimezone(UTC).isoformat(timespec="seconds"),
        "hoursOfTodayKnown": sum(v is not None for v in hours),
        "forecast": plan["forecast"],
        "windMw": round(wind),
        "seaForecast": plan["seaForecast"],
        "change": plan["change"],
        "planId": plan["planId"],
    }
    return {**sealed, "sha256": _digest(sealed)}


def _write(path: Path, content: dict[str, Any], mode: str) -> None:
    with path.open(mode, encoding="utf-8") as f:
        f.write(json.dumps(content, separators=(",", ":")) + "\n")


def seal(now: datetime | None = None) -> dict[str, Any]:
    """Writes tomorrow's file. An existing one is never replaced, so nobody can try twice."""
    content = make(now or datetime.now(UTC))
    FOLDER.mkdir(exist_ok=True)
    try:
        _write(FOLDER / f"{content['day']}.json", content, "x")
    except FileExistsError as exc:
        raise AppError("Tomorrow is already sealed.", code="ALREADY_SEALED") from exc
    keep_measured()
    return content


def _files() -> list[Path]:
    return sorted(FOLDER.glob("20??-??-??.json")) if FOLDER.is_dir() else []


def keep_measured() -> list[str]:
    """The live page shows only the last days, so a finished day is kept beside its sealed file."""
    live, kept = d.live_log(), []
    for path in _files():
        beside = path.with_suffix(".measured.json")
        day = date.fromisoformat(path.stem)
        rows = None if live is None else live["days"].get(day.isoformat())
        if beside.exists() or d.whole_day(rows) is None:
            continue
        before = d.measured_day(day - timedelta(days=1), live)
        if before is not None:
            _write(
                beside,
                {
                    # an hour that was never published stays empty: it cannot mark the forecast
                    "measured": [None if r is None else round(sum(r)) for r in rows],
                    "yesterday": [round(v) for v in before.sum(axis=1).tolist()],
                },
                "x",
            )
            kept.append(path.stem)
    return kept


def _measured(path: Path, live: dict[str, Any] | None) -> tuple[list[Any], list[Any] | None]:
    """What the grid operator measured on that day so far, and on the day before it."""
    beside = path.with_suffix(".measured.json")
    if beside.exists():
        kept = json.loads(beside.read_text(encoding="utf-8"))
        return kept["measured"], kept["yesterday"]
    day = date.fromisoformat(path.stem)
    rows = ((live or {}).get("days") or {}).get(day.isoformat()) or [None] * 24
    before = d.measured_day(day - timedelta(days=1), live) if live else None
    return (
        [None if r is None else round(sum(r)) for r in rows],
        None if before is None else [round(v) for v in before.sum(axis=1).tolist()],
    )


def _miss(guess: list[float], real: list[Any]) -> float | None:
    pairs = [(g, r) for g, r in zip(guess, real, strict=True) if r is not None]
    if not pairs:
        return None
    return round(100 * sum(abs(g - r) / r for g, r in pairs) / len(pairs), 1)


def _is_over(real: list[Any]) -> bool:
    """The last hour is published, and at most 3 hours were left out by the grid operator."""
    return real[23] is not None and sum(r is not None for r in real) >= 21


def record() -> dict[str, Any]:
    """Every sealed day, newest first, marked on the hours that are measured by now."""
    files = _files()
    live = d.live_log() if files else None
    out = []
    for path in files:
        content = json.loads(path.read_text(encoding="utf-8"))
        given = content.pop("sha256", None)
        real, before = _measured(path, live)
        hours = sum(r is not None for r in real)
        row = {
            **content,
            "sha256": given,
            "unchanged": given == _digest(content) and content["day"] == path.stem,
            "beforeTheDay": datetime.fromisoformat(content["madeAt"]).astimezone(d.DHAKA).date()
            < date.fromisoformat(content["day"]),
            "measured": real,
            "hoursMeasured": hours,
            "missPct": _miss(content["forecast"], real),
            "yesterdayMissPct": None if before is None else _miss(before, real),
            "peakCutMw": None,
        }
        if hours == 24:  # if users had followed the plan; nobody did
            after = max(r + c for r, c in zip(real, content["change"], strict=True))
            row["peakCutMw"] = round(max(real) - after)
        out.append(row)
    return {"days": out[::-1], "finished": sum(_is_over(r["measured"]) for r in out)}
