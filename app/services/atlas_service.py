"""The sea atlas: a saved analysis of the whole study area (app/data/sea_atlas.json).

`scripts/build_sea_atlas.py` made the file once, offline. Here it is only joined with the grid
columns it belongs to and compressed, once per process: opening the atlas calculates nothing.
"""

import gzip
import json
from functools import lru_cache

from app.schemas.resource import DEMO_DISCLAIMER
from app.services import study_grid


@lru_cache(maxsize=1)
def atlas_json() -> bytes:
    grid = study_grid.load()
    atlas = json.loads((study_grid.DATA / "sea_atlas.json").read_text(encoding="utf-8"))
    if len(atlas["zone"]) != len(grid):
        raise RuntimeError("sea_atlas.json does not match study_grid.csv: run build_sea_atlas.py")
    for name, digits in (("lat", 3), ("lon", 3), ("coast_km", 0), ("depth_m", 0), ("cyclones", 0)):
        atlas[name] = [round(float(v), digits) for v in grid.cols[name]]
    atlas["mean_ms"] = [round(float(v), 1) for v in grid.cols["mean_ws_ms"]]
    atlas["places"] = {name: list(at) for name, at in study_grid.PLACES.items()}
    atlas["sources"] = {
        "wind": f"ERA5 hourly wind {grid.meta['wind_years']} at {grid.meta['wind_height_m']} m",
        "depth": grid.meta["depth_source"],
        "storms": grid.meta["cyclone_source"],
    }
    atlas["disclaimer"] = DEMO_DISCLAIMER
    return json.dumps(atlas, separators=(",", ":")).encode()


@lru_cache(maxsize=1)
def atlas_gzip() -> bytes:
    return gzip.compress(atlas_json(), 6)
