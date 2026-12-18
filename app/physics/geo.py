"""Geodesy helpers, ported line for line from the frontend's `Geo` object
(`frontend/AeolusAi.html`). Pure functions, no I/O.

- `distance_m`: haversine great-circle distance on a sphere of radius 6371008.8 m (the
  mean Earth radius). Used to decide whether a turbine is `outside` its site circle. We use
  this formula rather than PostGIS `ST_Distance` (which measures on the WGS84 ellipsoid,
  about 0.3 % different) so that a turbine on the boundary gets the same answer as in the
  browser.
- `frame`: a local flat "tangent-plane" frame in metres around a site centre, the same
  one the layout generator and the 3D view use. x = east, z = **south** (Three.js
  convention: -z is north). Good to a few centimetres over a few kilometres.

The arithmetic is written in the same order as the JS, so the floating-point results match
(see tests/test_layout.py).
"""

import math
from dataclasses import dataclass

DEG = math.pi / 180
EARTH_RADIUS_M = 6371008.8


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres (frontend `Geo.distance`)."""
    dp = (lat2 - lat1) * DEG
    dl = (lon2 - lon1) * DEG
    a = math.sin(dp / 2) ** 2 + math.cos(lat1 * DEG) * math.cos(lat2 * DEG) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


@dataclass(frozen=True)
class Frame:
    """Local tangent-plane frame (frontend `Geo.frame`). Metres per degree at `lat0`."""

    lat0: float
    lon0: float
    m_lat: float  # metres per degree of latitude
    m_lon: float  # metres per degree of longitude

    def to_local(self, lat: float, lon: float) -> tuple[float, float]:
        """(lat, lon) -> (x east, z south) in metres."""
        return (lon - self.lon0) * self.m_lon, -(lat - self.lat0) * self.m_lat

    def to_geo(self, x: float, z: float) -> tuple[float, float]:
        """(x east, z south) in metres -> (lat, lon)."""
        return self.lat0 - z / self.m_lat, self.lon0 + x / self.m_lon


def frame(lat0: float, lon0: float) -> Frame:
    p = lat0 * DEG
    m_lat = 111132.92 - 559.82 * math.cos(2 * p) + 1.175 * math.cos(4 * p)
    m_lon = 111412.84 * math.cos(p) - 93.5 * math.cos(3 * p)
    return Frame(lat0=lat0, lon0=lon0, m_lat=m_lat, m_lon=m_lon)
