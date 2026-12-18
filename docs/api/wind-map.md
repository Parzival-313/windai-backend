# Wind map — `/api/v1/wind-map`

The dashboard's **Wind map** view (next to 2D and 3D) shows the **Global Wind Atlas (GWA)**
long-term mean wind speed at 100 m over Bangladesh and the Bay of Bengal.

**Display only (user decision 2026-12-18).** Nothing in AEOLUS calculates from these values:
yield, ML, finance and site design keep using the reference points. A test
(`test_no_calculation_service_imports_the_wind_map`) fails if another service imports it.

| Endpoint | Postman request | Auth |
|---|---|---|
| `GET /api/v1/wind-map/gwa` | Get Wind Map | none |
| `GET /api/v1/wind-map/gwa.png` | Get Wind Map Image | none |
| `GET /api/v1/wind-map/gwa/point?lat=&lon=` | Get Wind Map Point | none |

No sign-in: GWA is open data, and the map library loads the image without a token.
Postman: folder **Wind Map**, scenario requests in **Wind Map Tests (temporary)**.

---

## 1. Before you start

1. Rebuild once (new Python packages `tifffile`, `numpy`, `pillow`; `zstandard` was already
   there): `docker compose build --build-arg INSTALL_AGENTS=1 api worker`, then
   `docker compose up -d`.
2. The API needs internet access the first time: it calls GWA's country download
   `https://globalwindatlas.info/api/gis/country/BGD/wind-speed/100` (it redirects to a ~11 MB
   GeoTIFF on GWA's CDN). The file is cached in `CACHE_DIR/gwa/` (`/data/cache/gwa` in the
   container) for 30 days, so later calls and restarts don't download again.

## 2. Concepts

- **What GWA is.** A 250 m wind atlas (DTU Wind Energy, World Bank / ESMAP) made by
  downscaling ERA5 with terrain models. Licence CC BY 4.0: the `attribution` string must be
  shown with the map (the frontend does).
- **The file.** WGS84, 250 m pixels, 512×512 tiles, zstd compression with the TIFF
  floating-point predictor, with lower-resolution levels inside. The image uses the ~1 km level,
  point values the ~500 m level. Decoding uses `tifffile` + `zstandard`; the predictor is undone
  in numpy (`undo_float_predictor`) instead of installing the 28 MB `imagecodecs`.
- **Coverage.** Land and sea from 17.8°N to 26.7°N, 88.0°E to 92.7°E. The Sundarbans forest
  has no data in GWA (transparent on the map, `meanWsMs: null`).
- **Failures.** If GWA can't be reached and nothing is cached: `503 WIND_MAP_UNAVAILABLE`, and
  no new download is tried for 60 s. With an old cached file, the old file is used. An
  unreadable file is deleted and reported as 503.

Go analogy: like a Gin handler that lazily fills a `sync.Once` cache from an HTTP download,
with the file on disk as a second-level cache.

## 3. Endpoints

### `GET /gwa` → `WindMapOut`
`source`, `heightM` (100), `variable`, `bounds` `[west, south, east, north]`, `resolutionDeg`,
`imageUrl` (`/wind-map/gwa.png`, under the API base), `legend` `[{wsMs, color}]`,
`attribution`, `note`, `displayOnly: true`, `fetchedAt`. `503 WIND_MAP_UNAVAILABLE`.

### `GET /gwa.png`
`image/png`, `Cache-Control: public, max-age=86400`. Colours follow `legend` (3 → 6.5 m/s,
clamped), transparent where there is no data.

### `GET /gwa/point?lat=&lon=` → `WindMapPointOut`
`lat`, `lon`, `heightM`, `meanWsMs` (null outside the map or over no data), `resolutionDeg`,
`note`, `displayOnly: true`. `422` for lat/lon out of range.

Rate limits: 60/min for the map and image, 240/min for points (the map hover).

## 4. Frontend

`js/features/wind-map.js`: `app.setView('wind')` (top-bar **Wind map** button, or typing
`wind map` in the assistant) shows the 2D map with the GWA image under the sites, a legend,
the hover value, the "display only" note and the attribution.

## 5. Manual test checklist

- [ ] Get Wind Map → 200 (first call ~10 s), `displayOnly` true, bounds ≈ `[87.99, 17.84, 92.70, 26.66]`.
- [ ] Get Wind Map Image → a PNG (open it: Bangladesh, sea windier than inland).
- [ ] Get Wind Map Point (Cox's Bazar) → about 5.3 m/s; Point Outside Map → `null`; Bad Latitude → 422.
- [ ] Dashboard: click **Wind map**, hover the sea and land, check the legend and attribution;
      switch back to 2D/3D and the layer is gone.

## 6. Tests

```powershell
docker compose run --rm api pytest tests/test_wind_map.py -q
```
No network: the tests build a small GeoTIFF with GWA's encoding.

## 7. Code map

| File | What |
|---|---|
| `app/services/gwa_service.py` | download, disk/memory cache, decoding, PNG rendering |
| `app/api/routers/wind_map.py` | the three routes |
| `app/schemas/wind_map.py` | `WindMapOut`, `WindMapPointOut` |
| `frontend/js/features/wind-map.js` | map layer, legend, hover value |
