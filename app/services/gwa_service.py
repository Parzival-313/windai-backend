"""Global Wind Atlas (GWA) wind map — DISPLAY ONLY.

The map view shows GWA's long-term mean wind speed at 100 m. Nothing in AEOLUS calculates
from it: yield, ML, finance and site design keep using the reference points (user decision
2026-12-18). Keep it that way — do not import this module from a calculation service.

How it works
- GWA has no documented point or tile API. Its country download is a public API route that
  redirects to a Cloud-Optimised GeoTIFF on GWA's CDN:
  `https://globalwindatlas.info/api/gis/country/BGD/wind-speed/100`
  (WGS84, 250 m pixels, 512x512 tiles, zstd + floating-point predictor, overviews inside).
- The first request downloads it (~11 MB) and caches the file on disk; later requests and
  restarts reuse the cache (refreshed after `CACHE_DAYS`). A failed download is not retried
  for `RETRY_AFTER_S` seconds, so a GWA outage cannot turn every map request into a download.
- Rendering uses the file's own overviews: ~1 km pixels for the PNG, ~500 m for point values.
- Decoding needs only `tifffile` (reads the TIFF structure) and `zstandard`; the
  floating-point predictor is undone here in numpy (`undo_float_predictor`), which avoids the
  28 MB `imagecodecs` package.

Licence: GWA data is CC BY 4.0 — the attribution string must be shown with the map.
"""

from __future__ import annotations

import io
import logging
import math
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import numpy as np
import tifffile
import zstandard
from PIL import Image

from app.core.config import get_settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

COUNTRY = "BGD"
HEIGHT_M = 100
SOURCE_URL = f"https://globalwindatlas.info/api/gis/country/{COUNTRY}/wind-speed/{HEIGHT_M}"
ATTRIBUTION = (
    "Global Wind Atlas 3 (DTU Wind Energy, World Bank Group / ESMAP), CC BY 4.0 — "
    "globalwindatlas.info"
)
NOTE = (
    "Display only: GWA long-term mean wind speed at 100 m. Not used in any AEOLUS "
    "calculation; yields and finance use the AEOLUS reference points."
)
MAX_BYTES = 60 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 90.0
CACHE_DAYS = 30
RETRY_AFTER_S = 60.0
PNG_LEVEL = 2  # overview level: ~0.01 deg (~1 km) pixels
POINT_LEVEL = 1  # ~0.005 deg (~500 m)

# Legend: wind speed (m/s) -> colour. Values are clamped to the ends.
LEGEND: list[tuple[float, str]] = [
    (3.0, "#2b3a8c"),
    (4.0, "#2a78b6"),
    (4.5, "#2aa9a0"),
    (5.0, "#7cc66a"),
    (5.5, "#d6d84a"),
    (6.0, "#f7a541"),
    (6.5, "#e2533c"),
]
PNG_ALPHA = 210


class WindMapUnavailableError(AppError):
    """503. GWA could not be reached and nothing is cached yet."""

    status_code = 503
    code = "WIND_MAP_UNAVAILABLE"


@dataclass(frozen=True)
class Grid:
    """A north-up WGS84 raster: values[row, col], row 0 = north edge."""

    values: np.ndarray
    west: float
    north: float
    res_lon: float
    res_lat: float

    @property
    def east(self) -> float:
        return self.west + self.values.shape[1] * self.res_lon

    @property
    def south(self) -> float:
        return self.north - self.values.shape[0] * self.res_lat

    def at(self, lat: float, lon: float) -> float | None:
        row = math.floor((self.north - lat) / self.res_lat)
        col = math.floor((lon - self.west) / self.res_lon)
        if not (0 <= row < self.values.shape[0] and 0 <= col < self.values.shape[1]):
            return None
        value = float(self.values[row, col])
        return value if math.isfinite(value) else None


@dataclass(frozen=True)
class WindMap:
    png: bytes
    png_grid: Grid
    point_grid: Grid
    fetched_at: datetime


# --- decoding --------------------------------------------------------------------------------


def undo_float_predictor(raw: bytes, width: int, height: int) -> np.ndarray:
    """TIFF floating-point predictor (3) for float32: each row holds the 4 byte planes of its
    values (most significant first), byte-differenced along the row. Undo the differencing,
    then regroup the planes into big-endian floats."""
    rows = np.frombuffer(raw, np.uint8).reshape(height, 4 * width)
    rows = np.cumsum(rows, axis=1, dtype=np.uint8)
    planes = rows.reshape(height, 4, width).transpose(0, 2, 1)
    return np.ascontiguousarray(planes).view(">f4").reshape(height, width).astype(np.float32)


def _read_level(tif: tifffile.TiffFile, level: int) -> np.ndarray:
    page = tif.pages[level]
    if page.compression != 50000 or page.predictor != 3 or not page.is_tiled:
        raise ValueError(
            f"unexpected GeoTIFF layout (compression {page.compression}, "
            f"predictor {page.predictor}, tiled {page.is_tiled})"
        )
    height, width = page.shape[:2]
    tw, th = page.tilewidth, page.tilelength
    across = -(-width // tw)
    out = np.full((-(-height // th) * th, across * tw), np.nan, np.float32)
    decompressor = zstandard.ZstdDecompressor()
    fh = tif.filehandle
    for index, (offset, count) in enumerate(
        zip(page.dataoffsets, page.databytecounts, strict=True)
    ):
        if not count:
            continue
        fh.seek(offset)
        raw = decompressor.decompress(fh.read(count), max_output_size=tw * th * 4)
        r, c = divmod(index, across)
        out[r * th : (r + 1) * th, c * tw : (c + 1) * tw] = undo_float_predictor(raw, tw, th)
    return out[:height, :width]


def _georef(tif: tifffile.TiffFile) -> tuple[float, float, float, float]:
    """(west, north, east, south) of the full-resolution image, from its GeoTIFF tags."""
    page = tif.pages[0]
    scale = page.tags["ModelPixelScaleTag"].value
    tie = page.tags["ModelTiepointTag"].value
    height, width = page.shape[:2]
    west, north = float(tie[3]), float(tie[4])
    east, south = west + width * float(scale[0]), north - height * float(scale[1])
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("GeoTIFF is not in degrees (expected WGS84)")
    return west, north, east, south


def read_geotiff(data: bytes, levels: tuple[int, ...]) -> dict[int, Grid]:
    with tifffile.TiffFile(io.BytesIO(data)) as tif:
        west, north, east, south = _georef(tif)
        grids = {}
        for level in levels:
            values = _read_level(tif, min(level, len(tif.pages) - 1))
            values[values < 0] = np.nan  # nodata guard
            h, w = values.shape
            grids[level] = Grid(values, west, north, (east - west) / w, (north - south) / h)
        return grids


# --- rendering -------------------------------------------------------------------------------


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    return tuple(int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))


def colourise(values: np.ndarray) -> np.ndarray:
    """Wind speed -> RGBA (uint8); NaN -> transparent."""
    stops = np.array([s for s, _ in LEGEND])
    colours = np.array([_rgb(c) for _, c in LEGEND], dtype=float)
    v = np.clip(np.nan_to_num(values, nan=stops[0]), stops[0], stops[-1])
    rgba = np.zeros((*values.shape, 4), np.uint8)
    for ch in range(3):
        rgba[..., ch] = np.interp(v, stops, colours[:, ch]).round().astype(np.uint8)
    rgba[..., 3] = np.where(np.isfinite(values), PNG_ALPHA, 0)
    return rgba


def render_png(grid: Grid) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(colourise(grid.values), "RGBA").save(buf, "PNG", optimize=True)
    return buf.getvalue()


# --- download + cache ------------------------------------------------------------------------


def _cache_file() -> Path:
    for base in (get_settings().cache_dir, Path(tempfile.gettempdir())):
        folder = base / "gwa"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write-test"
            probe.write_bytes(b"")
            probe.unlink()
            return folder / f"{COUNTRY}_wind-speed_{HEIGHT_M}m.tif"
        except OSError:
            continue
    raise WindMapUnavailableError("No writable cache folder for the wind map.")


def download() -> bytes:
    """Call GWA's country GeoTIFF route (follows its redirect to the CDN)."""
    try:
        with (
            httpx.Client(timeout=DOWNLOAD_TIMEOUT_S, follow_redirects=True) as client,
            client.stream("GET", SOURCE_URL) as resp,
        ):
            resp.raise_for_status()
            chunks, size = [], 0
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("GWA file is larger than expected")
                chunks.append(chunk)
    except (httpx.HTTPError, ValueError) as exc:
        raise WindMapUnavailableError(
            "The Global Wind Atlas could not be reached. Try again in a minute.",
            details={"reason": str(exc)[:200]},
        ) from exc
    data = b"".join(chunks)
    if data[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):  # TIFF / BigTIFF
        raise WindMapUnavailableError("The Global Wind Atlas did not return a GeoTIFF.")
    return data


_lock = threading.Lock()
_state: dict[str, object] = {"map": None, "failed_at": 0.0}


def _build(data: bytes, fetched_at: datetime) -> WindMap:
    grids = read_geotiff(data, (PNG_LEVEL, POINT_LEVEL))
    return WindMap(
        png=render_png(grids[PNG_LEVEL]),
        png_grid=grids[PNG_LEVEL],
        point_grid=grids[POINT_LEVEL],
        fetched_at=fetched_at,
    )


def get_wind_map() -> WindMap:
    """The cached wind map; the first call downloads from GWA (or reads the disk cache)."""
    cached = _state["map"]
    if isinstance(cached, WindMap):
        return cached
    with _lock:
        cached = _state["map"]
        if isinstance(cached, WindMap):
            return cached
        path = _cache_file()
        fresh = path.exists() and time.time() - path.stat().st_mtime < CACHE_DAYS * 86400
        if fresh:
            data = path.read_bytes()
            fetched_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        else:
            if time.monotonic() - float(_state["failed_at"]) < RETRY_AFTER_S:
                raise WindMapUnavailableError(
                    "The Global Wind Atlas could not be reached. Try again in a minute."
                )
            try:
                data = download()
            except WindMapUnavailableError:
                _state["failed_at"] = time.monotonic()
                if not path.exists():
                    raise
                logger.warning("GWA download failed; using the older cached file")
                data = path.read_bytes()
            else:
                path.write_bytes(data)
            fetched_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        try:
            built = _build(data, fetched_at)
        except Exception as exc:  # any unreadable file: discard it, report 503
            path.unlink(missing_ok=True)  # a broken file must not stick
            raise WindMapUnavailableError(
                "The Global Wind Atlas file could not be read.",
                details={"reason": str(exc)[:200]},
            ) from exc
        _state["map"] = built
        logger.info("GWA wind map ready", extra={"fetched_at": fetched_at.isoformat()})
        return built


def reset_cache_for_tests() -> None:
    _state["map"] = None
    _state["failed_at"] = 0.0
