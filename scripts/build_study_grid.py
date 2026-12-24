"""Build app/data/study_grid.csv (+ .json): the sea cells the assistant searches for sites.

Run once, offline, with the ML pipeline's environment (needs h5py and scipy). From the repo root:

    backend/ml/gen_ml/.venv/Scripts/python.exe backend/scripts/build_study_grid.py

Inputs (large, local only, never committed)
- ERA5 hourly 10 m wind 2000-2018, 0.25 deg, whole study region: ignore/era5_hourly_raw/*.nc
- ERA5 hourly 10 m and 100 m wind around the coast: gen_ml/data/raw/era5/single_level/*
- GEBCO 2023 elevation, 15 arc-seconds; IBTrACS North Indian Ocean cyclone tracks
NOT used: gen_ml/data/processed/bob_offshore_grid.parquet, which is synthetic/interpolated.

Method
- Cells are 0.05 deg (~5 km): 12x12 GEBCO pixels. Kept: >= 90 % water, inside Bangladesh's sea.
- Wind: the 10 m mean and the energy-matched Weibull k per ERA5 node, moved to 100 m with the
  ERA5 100 m / 10 m ratio. The ratio is measured where 100 m data exist, elsewhere interpolated
  from those nodes by the node's water share. Then bilinear to the cells: neighbouring cells
  differ in depth and distance, but the wind detail is only as fine as ERA5 (~28 km).
"""

import csv
import glob
import json
import math
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import h5py
import numpy as np
from scipy import ndimage
from scipy.optimize import brentq
from scipy.special import gamma

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "backend/ml/gen_ml/data/raw"
OUT = ROOT / "backend/app/data"
WEST, EAST, SOUTH, NORTH = 89.0, 93.0, 15.5, 23.0  # STUDY_REGION in site_service.py
STEP = 0.05
PX = 240  # GEBCO pixels per degree
KM_PER_DEG = 111.195
CYCLONE_KM, CYCLONE_KT, CYCLONE_FROM = 100.0, 64.0, 1980
REGIONS_WITH_100M = [
    "bob_north",
    "chittagong_coast",
    "cox_bazar",
    "feni_coastal",
    "hatiya_island",
    "kutubdia_island",
    "sandwip_offshore",
    "sirajganj",
    "st_martins",
    "teknaf",
]


def dms(d: float, m: float, s: float) -> float:
    return round(d + m / 60 + s / 3600, 6)


# Bangladesh Gazette, Extraordinary, 14 January 2015 (WGS-84), after the ITLOS judgment of
# 14 March 2012 (Myanmar) and the Annex VII award of 7 July 2014 (India). (lat, lon)
INDIA = [
    (dms(21, 38, 40.2), dms(89, 9, 20.0)),
    (dms(21, 26, 43.6), dms(89, 10, 59.2)),
    (dms(21, 7, 44.8), dms(89, 13, 56.5)),
    (dms(18, 15, 54.12), dms(89, 21, 47.56)),
]
MYANMAR = [
    (dms(20, 42, 15.8), dms(92, 22, 7.2)),
    (dms(20, 40, 45.0), dms(92, 20, 29.0)),
    (dms(20, 39, 51.0), dms(92, 21, 11.5)),
    (dms(20, 37, 13.5), dms(92, 23, 42.3)),
    (dms(20, 35, 26.7), dms(92, 24, 58.5)),
    (dms(20, 33, 17.8), dms(92, 25, 46.0)),
    (dms(20, 26, 11.3), dms(92, 24, 52.4)),
    (dms(20, 22, 46.1), dms(92, 24, 9.1)),
    # 8 -> 9 is an arc bulging seaward; the straight line stays on the Bangladesh side of it
    (dms(20, 26, 39.2), dms(92, 9, 50.7)),
    (dms(20, 13, 6.3), dms(92, 0, 7.6)),
    (dms(20, 3, 32.0), dms(91, 50, 31.8)),
    (dms(17, 52, 34.06), dms(90, 15, 4.66)),
]
# The landward side only has to enclose the coast: land is removed by the water filter, and
# the border river Naf is narrower than a cell.
POLYGON = [*INDIA, *reversed(MYANMAR), (20.9, 92.28), (21.3, 92.4), (23.0, 92.4), (23.0, 89.1556)]


# --- wind ---------------------------------------------------------------------------------


def year_10m(path: str) -> dict:
    with h5py.File(path) as h:
        u, v = h["u10"][:].astype("f8"), h["v10"][:].astype("f8")
        lat, lon = h["latitude"][:], h["longitude"][:]
        month = h["valid_time"][:].astype("datetime64[s]").astype("datetime64[M]").astype(int) % 12
    s = np.hypot(u, v)
    return {
        "lat": lat,
        "lon": lon,
        "n": len(s),
        "s1": s.sum(0),
        "s3": (s**3).sum(0),
        # energy-weighted direction vector (the wind blows FROM -u, -v)
        "eu": (-u * s**2).sum(0),
        "ev": (-v * s**2).sum(0),
        "month_sum": np.stack([s[month == m].sum(0) for m in range(12)]),
        "month_n": np.array([(month == m).sum() for m in range(12)]),
    }


def weibull_k(m1: np.ndarray, m3: np.ndarray) -> np.ndarray:
    """The k whose Weibull has the same mean and the same mean cube (energy) as the data."""

    def solve(r: float) -> float:
        return brentq(lambda k: gamma(1 + 3 / k) / gamma(1 + 1 / k) ** 3 - r, 0.8, 8)

    return np.vectorize(solve)(m3 / m1**3)


def measured_ratios() -> dict[tuple[float, float], tuple[float, float]]:
    """ERA5 node -> (mean 100 m / mean 10 m, k 100 m / k 10 m), 2010-2018."""
    acc: dict = defaultdict(dict)
    for region in REGIONS_WITH_100M:
        for path in sorted(glob.glob(str(RAW / f"era5/single_level/{region}/*.nc"))):
            year = path[-7:-3]
            if int(year) > 2018:
                continue
            with h5py.File(path) as h:
                lat, lon = h["latitude"][:], h["longitude"][:]
                s = [
                    np.hypot(
                        h[f"{z}m_u_component_of_wind"][:].astype("f8"),
                        h[f"{z}m_v_component_of_wind"][:].astype("f8"),
                    )
                    for z in (10, 100)
                ]
            stats = np.stack([s[0].mean(0), (s[0] ** 3).mean(0), s[1].mean(0), (s[1] ** 3).mean(0)])
            for i, a in enumerate(lat):
                for j, b in enumerate(lon):
                    acc[round(float(a), 2), round(float(b), 2)][year] = stats[:, i, j]
    out = {}
    for node, years in acc.items():
        m = np.mean(list(years.values()), axis=0)
        k10, k100 = weibull_k(m[[0, 2]], m[[1, 3]])
        out[node] = (m[2] / m[0], k100 / k10)
    return out


# --- geometry -----------------------------------------------------------------------------


def inside(lat: np.ndarray, lon: np.ndarray, poly: list) -> np.ndarray:
    hit = np.zeros(lat.shape, bool)
    for (y1, x1), (y2, x2) in zip(poly, poly[1:] + poly[:1], strict=True):
        if y1 != y2:
            crosses = (y1 > lat) != (y2 > lat)
            hit ^= crosses & (lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1)
    return hit


def line_distance_km(lat: np.ndarray, lon: np.ndarray, line: list) -> np.ndarray:
    best = np.full(lat.shape, np.inf)
    kx = KM_PER_DEG * np.cos(np.radians(lat))
    for (y1, x1), (y2, x2) in zip(line, line[1:], strict=False):
        ax, ay = (x1 - lon) * kx, (y1 - lat) * KM_PER_DEG
        dx, dy = (x2 - x1) * kx, (y2 - y1) * KM_PER_DEG
        t = np.clip(-(ax * dx + ay * dy) / (dx**2 + dy**2), 0, 1)
        best = np.minimum(best, np.hypot(ax + t * dx, ay + t * dy))
    return best


def cyclone_tracks() -> tuple[list[np.ndarray], int]:
    storms: dict[str, list] = defaultdict(list)
    last = 0
    with open(RAW / "ibtracs/ibtracs_NI.csv", newline="") as f:
        for row in csv.DictReader(f):
            if not row["SEASON"].strip().isdigit() or int(row["SEASON"]) < CYCLONE_FROM:
                continue
            last = max(last, int(row["SEASON"]))
            wind = row["USA_WIND"].strip()
            if wind and float(wind) >= CYCLONE_KT:
                storms[row["SID"]].append((float(row["LAT"]), float(row["LON"])))
    return [np.array(t) for t in storms.values()], last


def bilinear(values: np.ndarray, lat: np.ndarray, lon: np.ndarray, grid: dict) -> np.ndarray:
    row = (grid["lat"][0] - lat) / 0.25  # ERA5 latitudes descend
    col = (lon - grid["lon"][0]) / 0.25
    return ndimage.map_coordinates(values, [row, col], order=1)


# --- build --------------------------------------------------------------------------------


def main() -> None:
    files = sorted(glob.glob(str(ROOT / "ignore/era5_hourly_raw/era5_hourly_wind_10m_*.nc")))
    assert len(files) == 19, f"expected 2000-2018, found {len(files)} files"
    with ProcessPoolExecutor(5) as pool:
        years = list(pool.map(year_10m, files))
    grid = {"lat": years[0]["lat"], "lon": years[0]["lon"]}
    total = {k: sum(y[k] for y in years) for k in ("n", "s1", "s3", "eu", "ev")}
    mean10 = total["s1"] / total["n"]
    k10 = weibull_k(mean10, total["s3"] / total["n"])
    monthly = np.stack([y["month_sum"] / y["month_n"][:, None, None] for y in years]).mean(0)

    # GEBCO with a 1 degree margin, so that the distance to a coast outside the box is right
    with h5py.File(RAW / "gebco/GEBCO_2023.hdf") as h:
        r0, c0 = round((SOUTH - 1 + 90) * PX), round((WEST - 1 + 180) * PX)
        r1, c1 = round((NORTH + 1 + 90) * PX), round((EAST + 1 + 180) * PX)
        assert abs(h["lat"][r0] - (SOUTH - 1 + 0.5 / PX)) < 1e-6
        assert abs(h["lon"][c0] - (WEST - 1 + 0.5 / PX)) < 1e-6
        elev = h["elevation"][r0:r1, c0:c1].astype("i4")
    land = elev >= 0
    labels, _ = ndimage.label(land)
    km_px = KM_PER_DEG / PX
    # "Coast" is real land: GEBCO also has dozens of sandbanks at 0-1 m, up to 40 km out.
    patch_km2 = np.bincount(labels.ravel()) * km_px**2 * math.cos(math.radians(21))
    patch_top = ndimage.maximum(elev, labels, np.arange(len(patch_km2)))
    shore = land & ((patch_km2 >= 3) & (patch_top >= 3))[labels]
    coast = ndimage.distance_transform_edt(
        ~shore, sampling=(km_px, km_px * math.cos(math.radians(21)))
    )

    # 10 m -> 100 m
    def water_share(lat: float, lon: float) -> float:
        r, c = round((lat - SOUTH + 1) * PX), round((lon - WEST + 1) * PX)
        window = (~land)[max(r - 30, 0) : max(r + 30, 0), max(c - 30, 0) : max(c + 30, 0)]
        return float(window.mean()) if window.size else 0.0  # north of 24 N: inland

    measured = measured_ratios()
    nodes = np.array([(water_share(*n), *r) for n, r in measured.items()])
    keys = list(measured)
    bins = np.array([0.0, 0.25, 0.5, 0.75, 1.0])

    def fit(rows: np.ndarray) -> list[np.ndarray]:
        """Piecewise-linear least squares of each ratio against the water share."""
        basis = np.stack([np.interp(rows[:, 0], bins, row) for row in np.eye(len(bins))], axis=1)
        return [np.linalg.lstsq(basis, rows[:, c], rcond=None)[0] for c in (1, 2)]

    # Check: leave out every node of the same 0.5 degree block, predict it, compare.
    block = np.array([(int(a * 2), int(b * 2)) for a, b in keys])
    errors = []
    for b in {tuple(x) for x in block}:
        test = (block == b).all(1)
        model = fit(nodes[~test])[0]
        for share, ratio, _ in nodes[test]:
            if share >= 0.75:
                errors.append(np.interp(share, bins, model) / ratio - 1)
    wind_error = float(np.sqrt(np.mean(np.square(errors))))

    curves = fit(nodes)
    ratio, k_ratio = np.empty_like(mean10), np.empty_like(mean10)
    for i, a in enumerate(grid["lat"]):
        for j, b in enumerate(grid["lon"]):
            node = (round(float(a), 2), round(float(b), 2))
            if node in measured:
                ratio[i, j], k_ratio[i, j] = measured[node]
            else:
                share = water_share(float(a), float(b)) if 88 <= b <= 94 else 0.0
                ratio[i, j], k_ratio[i, j] = (np.interp(share, bins, c) for c in curves)

    # cells
    size = round(STEP * PX)
    ny, nx = round((NORTH - SOUTH) / STEP), round((EAST - WEST) / STEP)

    def cells(a: np.ndarray) -> np.ndarray:
        core = a[PX : PX + ny * size, PX : PX + nx * size]
        return core.reshape(ny, size, nx, size).transpose(0, 2, 1, 3).reshape(ny, nx, -1)

    lat, lon = np.meshgrid(
        SOUTH + STEP * (np.arange(ny) + 0.5), WEST + STEP * (np.arange(nx) + 0.5), indexing="ij"
    )
    share = 1 - cells(land).mean(-1)
    keep = (share >= 0.9) & inside(lat, lon, POLYGON)
    lat, lon = lat[keep], lon[keep]
    depth = -cells(elev)[keep]
    cols: dict[str, np.ndarray] = {
        "lat": lat.round(3),
        "lon": lon.round(3),
        "depth_m": np.median(depth, axis=1).round(0),
        "depth_min_m": np.percentile(depth, 5, axis=1).round(0),
        "depth_max_m": np.percentile(depth, 95, axis=1).round(0),
        "coast_km": cells(coast)[keep].mean(-1).round(1),
        "border_km": np.minimum(
            line_distance_km(lat, lon, INDIA), line_distance_km(lat, lon, MYANMAR)
        ).round(1),
    }
    ws = bilinear(mean10 * ratio, lat, lon, grid)
    k = bilinear(k10 * k_ratio, lat, lon, grid)
    cols["mean_ws_ms"] = ws.round(3)
    cols["weibull_a"] = (ws / gamma(1 + 1 / k)).round(3)
    cols["weibull_k"] = k.round(3)
    eu, ev = (bilinear(total[c], lat, lon, grid) for c in ("eu", "ev"))
    cols["dir_deg"] = (np.degrees(np.arctan2(eu, ev)) % 360).round(0) % 360
    months = np.stack([bilinear(m * ratio, lat, lon, grid) for m in monthly])
    for q in range(4):
        cols[f"q{q + 1}_ms"] = months[q * 3 : q * 3 + 3].mean(0).round(3)
    cols["monthly_std_ms"] = months.std(0).round(3)
    tracks, last_year = cyclone_tracks()
    hits = np.zeros(lat.shape, int)
    for t in tracks:
        dy = (t[:, 0][:, None] - lat) * KM_PER_DEG
        dx = (t[:, 1][:, None] - lon) * KM_PER_DEG * np.cos(np.radians(lat))
        hits += (np.hypot(dx, dy) <= CYCLONE_KM).any(0)
    cols["cyclones"] = hits

    with open(OUT / "study_grid.csv", "w", newline="\n") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(cols)
        for row in zip(*(c.tolist() for c in cols.values()), strict=True):
            writer.writerow([f"{v:g}" for v in row])
    meta = {
        "cells": len(lat),
        "step_deg": STEP,
        "wind_height_m": 100,
        "wind_years": "2000-2018",
        "wind_source": "ERA5 hourly 10 m wind, 0.25 deg, scaled to 100 m with ERA5 100 m / 10 m",
        "wind_error_pct": round(wind_error * 100, 1),
        "wind_error_note": "RMS error of the 10 m to 100 m step at sea, checked on held-out nodes",
        "depth_source": "GEBCO 2023, 15 arc-seconds",
        "cyclone_source": f"IBTrACS {CYCLONE_FROM}-{last_year}: storms with winds of "
        f"{CYCLONE_KT:g} kt or more passing within {CYCLONE_KM:g} km",
        "border_source": "Bangladesh Gazette, 14 January 2015 (ITLOS 2012, Annex VII award 2014)",
        "sea_polygon": POLYGON,
    }
    (OUT / "study_grid.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")

    print({k: v for k, v in meta.items() if k != "sea_polygon"}, "held-out nodes:", len(errors))
    for name, c in cols.items():
        print(f"{name:15} min {c.min():9.2f}  median {np.median(c):9.2f}  max {c.max():9.2f}")
    fixed = (cols["depth_m"] >= 5) & (cols["depth_m"] <= 50)
    print("5-50 m deep:", int(fixed.sum()), "cells")


if __name__ == "__main__":
    main()
