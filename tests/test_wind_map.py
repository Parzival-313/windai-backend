"""GWA wind map (display only): decoding, rendering, caching, endpoints. No network: the GWA
download is replaced by a small GeoTIFF built here with the same encoding GWA uses (tiled,
zstd, floating-point predictor)."""

import io

import numpy as np
import pytest
import tifffile
import zstandard
from PIL import Image

from app.services import gwa_service

WEST, NORTH, RES = 90.0, 24.0, 0.25  # 8 x 8 pixels: 90-92 E, 22-24 N
TILE = 16


def _encode_tile(values: np.ndarray) -> bytes:
    """The inverse of gwa_service.undo_float_predictor, then zstd."""
    th, tw = values.shape
    planes = values.astype(">f4").view(np.uint8).reshape(th, tw, 4).transpose(0, 2, 1)
    rows = planes.reshape(th, 4 * tw).astype(np.int16)
    diff = np.diff(rows, axis=1, prepend=0).astype(np.uint8)
    return zstandard.ZstdCompressor().compress(diff.tobytes())


def make_geotiff(values: np.ndarray) -> bytes:
    h, w = values.shape
    padded = np.full((TILE, TILE), np.nan, np.float32)
    padded[:h, :w] = values
    buf = io.BytesIO()
    tifffile.imwrite(
        buf,
        data=iter([_encode_tile(padded)]),
        shape=(h, w),
        dtype="float32",
        tile=(TILE, TILE),
        compression="zstd",
        extratags=[
            (318, "H", 1, 3),  # placeholder, renumbered to Predictor (317) below
            (33550, "d", 3, (RES, RES, 0.0)),
            (33922, "d", 6, (0.0, 0.0, 0.0, WEST, NORTH, 0.0)),
        ],
    )
    # tifffile cannot encode the floating-point predictor and writes no Predictor tag, so the
    # (already predictor-encoded) tiles were tagged with placeholder tag 318 = 3; renumber it
    # to 317 (Predictor). 318 sits right after 317, so the IFD stays sorted.
    placeholder = b"\x3e\x01\x03\x00\x01\x00\x00\x00\x03\x00"
    data = buf.getvalue()
    assert data.count(placeholder) == 1
    return data.replace(placeholder, b"\x3d" + placeholder[1:])


def sample_values() -> np.ndarray:
    v = np.linspace(3.0, 6.5, 64, dtype=np.float32).reshape(8, 8)
    v[0, 0] = np.nan  # no data
    return v


@pytest.fixture
def fake_gwa(monkeypatch, tmp_path):
    calls = {"n": 0}
    data = make_geotiff(sample_values())

    def download():
        calls["n"] += 1
        return data

    monkeypatch.setattr(gwa_service, "download", download)
    monkeypatch.setattr(gwa_service, "_cache_file", lambda: tmp_path / "gwa.tif")
    gwa_service.reset_cache_for_tests()
    yield calls
    gwa_service.reset_cache_for_tests()


def test_predictor_round_trip():
    values = np.random.default_rng(1).uniform(0, 10, (4, 5)).astype(np.float32)
    raw = zstandard.ZstdDecompressor().decompress(_encode_tile(values))
    assert np.array_equal(gwa_service.undo_float_predictor(raw, 5, 4), values)


def test_reads_values_and_georeference():
    grid = gwa_service.read_geotiff(make_geotiff(sample_values()), (0,))[0]
    assert (grid.west, grid.north, grid.east, grid.south) == (90.0, 24.0, 92.0, 22.0)
    assert grid.at(23.9, 90.1) is None  # the NaN pixel
    assert grid.at(23.9, 90.3) == pytest.approx(sample_values()[0, 1])
    assert grid.at(22.1, 91.9) == pytest.approx(6.5)
    assert grid.at(21.0, 91.0) is None  # outside


def test_png_is_transparent_where_there_is_no_data():
    grid = gwa_service.read_geotiff(make_geotiff(sample_values()), (0,))[0]
    img = Image.open(io.BytesIO(gwa_service.render_png(grid)))
    assert img.mode == "RGBA" and img.size == (8, 8)
    assert img.getpixel((0, 0))[3] == 0
    assert img.getpixel((1, 0))[3] == gwa_service.PNG_ALPHA
    assert img.getpixel((7, 7))[:3] == gwa_service._rgb(gwa_service.LEGEND[-1][1])


def test_endpoints_and_single_download(client, fake_gwa):
    r = client.get("/api/v1/wind-map/gwa")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["bounds"] == [90.0, 22.0, 92.0, 24.0]
    assert body["displayOnly"] is True and "Not used in any AEOLUS calculation" in body["note"]
    assert "CC BY 4.0" in body["attribution"]

    png = client.get("/api/v1/wind-map/gwa.png")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"

    p = client.get("/api/v1/wind-map/gwa/point", params={"lat": 22.1, "lon": 91.9}).json()
    assert p["meanWsMs"] == 6.5 and p["displayOnly"] is True
    out = client.get("/api/v1/wind-map/gwa/point", params={"lat": 10, "lon": 80}).json()
    assert out["meanWsMs"] is None
    assert fake_gwa["n"] == 1  # downloaded once, then served from memory


def test_disk_cache_survives_a_restart(client, fake_gwa):
    assert client.get("/api/v1/wind-map/gwa").status_code == 200
    gwa_service.reset_cache_for_tests()  # like a process restart
    assert client.get("/api/v1/wind-map/gwa").status_code == 200
    assert fake_gwa["n"] == 1


def test_unreachable_gwa_is_503_and_not_retried_at_once(client, monkeypatch, tmp_path):
    calls = {"n": 0}

    def down():
        calls["n"] += 1
        raise gwa_service.WindMapUnavailableError("The Global Wind Atlas could not be reached.")

    monkeypatch.setattr(gwa_service, "download", down)
    monkeypatch.setattr(gwa_service, "_cache_file", lambda: tmp_path / "gwa.tif")
    gwa_service.reset_cache_for_tests()
    for _ in range(3):
        r = client.get("/api/v1/wind-map/gwa")
        assert r.status_code == 503 and r.json()["error"]["code"] == "WIND_MAP_UNAVAILABLE"
    assert calls["n"] == 1
    gwa_service.reset_cache_for_tests()


def test_broken_file_is_discarded(client, monkeypatch, tmp_path):
    path = tmp_path / "gwa.tif"
    monkeypatch.setattr(gwa_service, "download", lambda: b"II*\x00garbage")
    monkeypatch.setattr(gwa_service, "_cache_file", lambda: path)
    gwa_service.reset_cache_for_tests()
    r = client.get("/api/v1/wind-map/gwa")
    assert r.status_code == 503
    assert not path.exists()
    gwa_service.reset_cache_for_tests()


def test_no_calculation_service_imports_the_wind_map():
    """Display only: yield, ML, finance, design and chat must not read GWA values."""
    import pathlib

    services = pathlib.Path(gwa_service.__file__).parent
    for path in services.glob("*.py"):
        if path.name == "gwa_service.py":
            continue
        assert "gwa_service" not in path.read_text(encoding="utf-8"), path.name
