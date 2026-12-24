"""Build app/data/sea_atlas.json: the saved AI analysis of the whole study area.

Run once, offline, after build_study_grid.py and with the same environment. From the repo root:

    backend/ml/gen_ml/.venv/Scripts/python.exe backend/scripts/build_sea_atlas.py

The app only reads the result, so opening the atlas calculates nothing. For each of the ~5 km sea
cells of study_grid.csv it holds:

- `zone`: k-means groups of cells that are alike in wind, season, depth, distance and storms;
- `month_ms`: the average wind at 100 m in each calendar month, 2000-2018;
- `block`: what rules the cell out for a standard wind farm (the limits of study_grid.blockers);
- `order`: a greedy build order. Each step adds the place with the best energy after a deduction
  for distance and storms and a bonus for blowing while the places already chosen are calm;
- `partner_pct` (per ERA5 node): in the hours when A is calm (< 4 m/s), how often B has a working
  wind (>= 6 m/s), from 19 years of hourly wind.

The deductions and the bonus (WEIGHTS) are stated choices, not fitted to data.
"""

import glob
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
from sklearn.cluster import KMeans

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "backend/app/data"
sys.path.insert(0, str(ROOT / "backend"))

from app.physics.aep import STD_AIR_DENSITY  # noqa: E402
from app.services import study_grid  # noqa: E402

CALM_MS, WORKING_MS = 4.0, 6.0
ZONES = 6
# Names given to the groups after looking at them, matched by the centre of each group.
ZONE_NAMES = {
    "Deep western bay": (18.7, 90.0),
    "Deep eastern bay": (19.7, 90.4),
    "Western shelf": (20.9, 89.9),
    "Eastern shelf": (20.7, 91.4),
    "Meghna shallows": (21.8, 90.8),
    "Teknaf coast": (20.9, 92.0),
}
BLOCK_MW = 100  # one build step: 100 MW in a ~29 km2 cell
STEPS = 100
MIN_GAP_KM = 9.0  # leaves at least one empty cell between farms
WEIGHTS = {"distance": 0.20, "storms": 0.08, "partner": 0.30}
# the 6.2 MW class of the turbine table, the best class in every cell
CURVE = SimpleNamespace(v_in=3.0, v_rated=10.5, v_out=25.0, rated_kw=6200.0)
BLOCKS = ["open", "too deep", "too shallow", "too close to shore", "sea border", "Sundarbans"]


def year(path: str) -> tuple[np.ndarray, np.ndarray]:
    with h5py.File(path) as h:
        rows = np.flatnonzero((h["latitude"][:] >= 15.4) & (h["latitude"][:] <= 23.1))
        cols = np.flatnonzero((h["longitude"][:] >= 88.9) & (h["longitude"][:] <= 93.1))
        box = slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1)
        assert h["latitude"][rows[0]] == 23.0 and h["longitude"][cols[0]] == 89.0
        speed = np.hypot(h["u10"][:, box[0], box[1]], h["v10"][:, box[0], box[1]]).astype("f4")
        time = h["valid_time"][:].astype("datetime64[s]").astype("datetime64[M]").astype(int) % 12
    return speed, time


def main() -> None:
    files = sorted(glob.glob(str(ROOT / "ignore/era5_hourly_raw/era5_hourly_wind_10m_*.nc")))
    assert len(files) == 19, f"expected 2000-2018, found {len(files)} files"
    with ProcessPoolExecutor(5) as pool:
        parts = list(pool.map(year, files))
    speed = np.concatenate([p[0] for p in parts])
    month = np.concatenate([p[1] for p in parts])

    c = study_grid.load().cols
    total = len(c["lat"])
    # month by month: the 10 m shape of the year, on the grid's own 100 m mean
    row, col = (23.0 - c["lat"]) / 0.25, (c["lon"] - 89.0) / 0.25

    def bilinear(a: np.ndarray) -> np.ndarray:
        r, q = np.floor(row).astype(int), np.floor(col).astype(int)
        r, q = np.minimum(r, a.shape[0] - 2), np.minimum(q, a.shape[1] - 2)
        fr, fq = row - r, col - q
        top = a[r, q] * (1 - fq) + a[r, q + 1] * fq
        return top * (1 - fr) + (a[r + 1, q] * (1 - fq) + a[r + 1, q + 1] * fq) * fr

    mean10 = bilinear(speed.mean(0))
    months = np.stack([bilinear(speed[month == m].mean(0)) for m in range(12)])
    months *= c["mean_ws_ms"] / mean10
    for q in range(4):  # must agree with the seasonal columns made by build_study_grid.py
        assert np.abs(months[q * 3 : q * 3 + 3].mean(0) - c[f"q{q + 1}_ms"]).max() < 0.1

    # the ERA5 node of every cell, and how often one works while another is calm
    flat = np.rint(row).astype(int) * speed.shape[2] + np.rint(col).astype(int)
    nodes, node = np.unique(flat, return_inverse=True)
    level = np.array([c["mean_ws_ms"][node == n].mean() for n in range(len(nodes))])
    v = speed.reshape(len(speed), -1)[:, nodes]
    v = v * (level / v.mean(0))
    calm, working = (v < CALM_MS).astype("f4"), (v >= WORKING_MS).astype("f4")
    partner = calm.T @ working / calm.sum(0)[:, None]

    refs = json.loads((DATA / "reference_sites.json").read_text(encoding="utf-8"))
    refs = [r for r in (refs["sites"] if isinstance(refs, dict) else refs) if r["state"] == "BD"]
    nearest = np.argmin([study_grid.distance_km(r["lat"], r["lon"]) for r in refs], axis=0)
    density = np.array([r["air_density"] for r in refs])[nearest]
    cf = study_grid.capacity_factors(CURVE, STD_AIR_DENSITY) * density / STD_AIR_DENSITY

    # what rules a cell out, the most basic reason first
    masks = list(study_grid.blockers(max_depth_m=50, min_coast_km=5, max_coast_km=None).values())
    block = np.zeros(total, int)
    for code, i in ((5, 4), (4, 3), (3, 2), (2, 1), (1, 0)):
        block[masks[i]] = code
    open_cells = np.flatnonzero(block == 0)

    # zones
    monsoon = months[5:8].mean(0) / c["mean_ws_ms"]
    features = np.stack(
        [c["mean_ws_ms"], monsoon, np.log10(c["depth_m"].clip(3)), c["coast_km"], c["cyclones"]], 1
    )
    scaled = (features - features.mean(0)) / features.std(0)
    zone = KMeans(ZONES, n_init=20, random_state=7).fit_predict(scaled)

    # build order
    value = cf / cf[open_cells].max()
    value = value - WEIGHTS["distance"] * c["coast_km"] / 100
    value = value - WEIGHTS["storms"] * c["cyclones"] / c["cyclones"].max()
    chosen: list[int] = []
    free = np.zeros(total, bool)
    free[open_cells] = True
    while free.any() and len(chosen) < STEPS:
        bonus = partner[node[chosen]].mean(0)[node] if chosen else np.zeros(total)
        best = int(np.argmax(np.where(free, value + WEIGHTS["partner"] * bonus, -9)))
        chosen.append(best)
        free &= study_grid.distance_km(c["lat"][best], c["lon"][best]) >= MIN_GAP_KM

    names, zones = list(ZONE_NAMES), []
    for z in range(ZONES):
        k = zone == z
        centre = (c["lat"][k].mean(), c["lon"][k].mean())
        gap = [np.hypot(centre[0] - a, centre[1] - b) for a, b in ZONE_NAMES.values()]
        assert min(gap) < 0.4, f"zone {z} at {centre} has no name: look at the groups again"
        zones.append(
            {
                "name": names[int(np.argmin(gap))],
                "cells": int(k.sum()),
                "open": int((k & (block == 0)).sum()),
                "wind_ms": round(float(c["mean_ws_ms"][k].mean()), 1),
                "cf_pct": round(float(cf[k].mean() * 100), 1),
                "depth_m": round(float(np.median(c["depth_m"][k]))),
                "coast_km": round(float(np.median(c["coast_km"][k]))),
                "cyclones": round(float(np.median(c["cyclones"][k]))),
                "month_ms": [round(float(m[k].mean()), 1) for m in months],
            }
        )
    assert len({z["name"] for z in zones}) == ZONES

    out = {
        "step_deg": study_grid.load().meta["step_deg"],
        "block_mw": BLOCK_MW,
        "calm_ms": CALM_MS,
        "working_ms": WORKING_MS,
        "blocks": BLOCKS,
        "zones": zones,
        "zone": zone.tolist(),
        "block": block.tolist(),
        "node": node.tolist(),
        "cf_pct": (cf * 100).round(1).tolist(),
        "month_ms": [[round(float(x), 1) for x in m] for m in months],
        "calm_pct": (calm.mean(0) * 100).round().astype(int).tolist(),
        "partner_pct": (partner * 100).round().astype(int).tolist(),
        "order": chosen,
    }
    for z in zones:
        print(z)
    print("first", [study_grid.describe(c["lat"][i], c["lon"][i]) for i in chosen[:8]])
    print("steps", len(chosen), "cells per reason", np.bincount(block))
    text = json.dumps(out, separators=(",", ":")) + "\n"
    (DATA / "sea_atlas.json").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
