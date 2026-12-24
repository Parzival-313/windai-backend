"""Hourly output of the ten best Sea Atlas farms in 2026, from real weather and day-ahead forecasts.

    python scripts/build_sea_wind.py <folder>

Offline only. The folder holds two kinds of Open-Meteo answers for the first ten places of the
build order: `wx_real.json` (archive API, ERA5, wind_speed_100m) and `wx_fc*.json` (previous-runs
API, wind_speed_80m/120m_previous_day1). Output is the share of full power, physics only, with the
6.2 MW turbine class: no AI correction and no losses.
"""

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CUT_IN, RATED, CUT_OUT = 3.0, 10.5, 25.0  # class g62, as in the turbine table
FARMS, FIRST = 10, "2026-01-01"


def share(v: float) -> float:
    if v < CUT_IN or v >= CUT_OUT:
        return 0.0
    return 1.0 if v >= RATED else (v**3 - CUT_IN**3) / (RATED**3 - CUT_IN**3)


def at_100m(low: float, high: float) -> float:
    """Between the 80 m and 120 m forecast, on the usual power-law profile."""
    if low <= 0 or high <= 0:
        return (low + high) / 2
    return low * (100 / 80) ** (math.log(high / low) / math.log(120 / 80))


def main(folder: Path) -> None:
    hours: dict[str, dict[str, list[list[float]]]] = {}

    def add(kind: str, place: dict, speeds: list) -> None:
        for t, v in zip(place["hourly"]["time"], speeds, strict=True):
            if v is not None and t[:10] >= FIRST:
                day = hours.setdefault(
                    t[:10], {"real": [[] for _ in range(24)], "forecast": [[] for _ in range(24)]}
                )
                day[kind][int(t[11:13])].append(share(v))

    for place in json.loads((folder / "wx_real.json").read_text())[:FARMS]:
        add("real", place, place["hourly"]["wind_speed_100m"])
    for file in sorted(folder.glob("wx_fc[0-9].json")):
        for place in json.loads(file.read_text())[:FARMS]:
            h = place["hourly"]
            pairs = zip(
                h["wind_speed_80m_previous_day1"], h["wind_speed_120m_previous_day1"], strict=True
            )
            add(
                "forecast",
                place,
                [None if a is None or b is None else at_100m(a, b) for a, b in pairs],
            )
    full = {
        d: {k: [round(sum(x) / FARMS, 3) for x in v] for k, v in kinds.items()}
        for d, kinds in sorted(hours.items())
        if all(len(x) == FARMS for v in kinds.values() for x in v)
    }
    out = {"farms": FARMS, "turbine": "g62", "days": full}
    target = ROOT / "app" / "data" / "sea_wind_2026.json"
    target.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    real = [x for d in full.values() for x in d["real"]]
    ahead = [x for d in full.values() for x in d["forecast"]]
    miss = sum(abs(a - b) for a, b in zip(real, ahead, strict=True)) / len(real)
    print(
        len(full),
        "days",
        min(full),
        max(full),
        "real",
        round(sum(real) / len(real), 4),
        "forecast",
        round(sum(ahead) / len(ahead), 4),
        "miss",
        round(miss, 4),
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
