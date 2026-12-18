# Sites — `/api/v1/sites`

Circular wind-farm sites (centre + radius), one turbine class per site, and their turbine
layouts. The backend generates the **same layout as the browser** (a Python port of the
frontend's `generateLayout`), stores it, and keeps hand-dragged turbines.

> **Placeholder numbers.** The limits, defaults, spacing factors and keep-out rule below are
> the frontend's numbers, and those are placeholders (decision 2026-11-21). They live in
> `app/schemas/sites.py` and `app/physics/layout.py`; changing them needs no migration.
> Layouts also depend on the turbine classes' rotor diameter `D`, which is a placeholder too
> (see `docs/api/turbines.md`).

| Endpoint | Postman request | Auth |
|---|---|---|
| `GET /api/v1/sites` | List Sites | Bearer |
| `POST /api/v1/sites` | Create Site | Bearer |
| `GET /api/v1/sites/{id}` | Get Site | Bearer |
| `PATCH /api/v1/sites/{id}` | Update Site | Bearer |
| `DELETE /api/v1/sites/{id}` | Delete Site | Bearer |
| `GET /api/v1/sites/{id}/turbines` | List Turbines | Bearer |
| `PUT /api/v1/sites/{id}/turbines` | Replace Turbines | Bearer |
| `POST /api/v1/sites/{id}/layout/generate` | Generate Layout | Bearer |
| `PATCH /api/v1/sites/{id}/turbines/{label}` | Move Turbine | Bearer |

Postman: folder **Sites** in `docs/postman/postman_collection.json`.

---

## 1. Before you start

1. **Apply the migration.** Tables `sites` and `turbines` come from migration `0004`. The API
   runs `alembic upgrade head` when it starts. Step 3 also added a Python dependency
   (`shapely`), so the containers must be **rebuilt**, not just restarted (a plain
   `docker compose restart api` would keep the old image and fail with
   `ModuleNotFoundError: shapely`):

   ```powershell
   docker compose up -d --build api worker
   ```

   This migrates whichever database `DATABASE_URL` in `.env` points to (**Neon** if it is set).
   Check with `docker compose exec api alembic current`, which should print `0004 (head)`.
2. **Seed Cox's Bazar** (once; running it again changes nothing). This **writes to Neon** if
   `DATABASE_URL` points there, and needs the admin user to exist:

   ```powershell
   docker compose exec api python -m app.cli seed-sites
   ```

   Expected: `Created Cox's Bazar (<uuid>): g62, radius 3000 m, 16/16 turbines placed.`
3. **Log in.** Send **Login** in the *Authentication* folder first (see `docs/api/auth.md`).
4. Send **Create Site**: it stores the new site's id in the environment variable `siteId`,
   which every other request in the folder uses.

## 2. Concepts

### How a site is stored (PostGIS geography)

The centre and every turbine are a PostGIS `geography(Point, 4326)` column. `4326` is the
code for WGS84, the GPS coordinate system. "Geography" means PostGIS treats the value as a
point on the round Earth, so later steps can ask spatial questions in metres (`ST_DWithin`,
`ST_Intersects`) using a GIST index. A GIST index is like a B-tree, but for 2-D space.
Internally a point is a small binary value written **longitude first**:
`POINT(92.0053 21.4347)`. In Go you might have used two `float8` columns; here one column
holds both coordinates. The API always shows plain `lat` / `lon` numbers, and they come
back exactly as stored (no rounding).

**`outside`** (turbine farther from the centre than the radius) is **not stored**. It is
recomputed in Python with the frontend's own haversine formula (Earth radius
6 371 008.8 m), not PostGIS `ST_Distance`. PostGIS measures on the ellipsoid, about 0.3 %
different, which could flip a turbine sitting right on the boundary.

### How the layout is generated

Picture a brick wall laid flat on the map and turned so its rows run across the wind:

1. `layoutDir` is the direction the wind comes **from** (0 = N, clockwise). Rows run across it.
2. Turbines in a row are `a·D` apart (crosswind) and rows are `b·D` apart (downwind),
   where `D` is the class's rotor diameter. Every other row is shifted by half a step, like
   bricks, so no turbine stands directly behind another.
3. Only points inside `Rin = max(radius − 0.6·D, 0.5·D)` are used, so rotors stay inside
   the circle.
4. The spacing pairs `[a, b]` are tried widest first: `[4,7] → [3.5,6] → [3,5] → [2.5,4] →
   [2,3] → [1.6,2.2]`. The first pair that fits all turbines is used. If none fits, the
   tightest pair is used and fewer turbines are placed (`placed < requested`). That is
   allowed, not an error.
5. The points nearest the centre are kept, sorted by row, then along the row, and named
   `T01, T02, …`.
6. With **keep manual**, dragged turbines (`manual: true`) stay put and keep their ids.
   Grid points closer than `0.75·a·D` to them are skipped, and generated turbines take the
   free numbers.

**Parity with the browser:** for the same inputs the backend returns the same turbines as
the frontend, bit for bit. Two JavaScript details needed care:
- `Math.hypot` and `Math.sin/cos` can differ from Python in the last bit. Many grid points
  are exactly the same distance from the centre, so that last bit decides which one is
  picked.
- The backend therefore copies V8's `Math.hypot` algorithm and uses a table of V8's
  sin/cos values for whole degrees (`app/physics/js_trig.py`, generated by Node).

**One deliberate difference:** in the frontend `layoutInfo.relaxed` is always `true` (a
small bug: it compares a newly built array by reference). The backend returns what it is
meant to say: `true` only when the widest spacing `[4, 7]` did not fit.

### When the layout is regenerated (PATCH)

| You change | What happens to the turbines |
|---|---|
| `lat` / `lon` (centre moves) | all cleared, fresh layout; dragged turbines are dropped |
| `radius`, `count`, `model`, `layoutDir` | regenerated; dragged turbines **kept** |
| `name`, `color`, `layoutAligned` | nothing |

This follows the frontend's `updateSite`, with one safety difference: the backend reacts
only when a value **really changes**. A client that sends the whole object back
(unchanged `lat`/`lon`) does not wipe the dragged turbines. Changing `layoutDir` also sets
`layoutAligned` to `false` (as the frontend's direction slider does), unless the same
request sends `layoutAligned`.

### Limits, defaults and other numbers

| Field | Allowed | Default on create | Source |
|---|---|---|---|
| `name` | 1–48 chars, trimmed | `New site` | frontend `#fName`, `addSite` |
| `lat` | −85 … 85 | required | frontend `relocate()` |
| `lon` | −180 … 180 | required | frontend `relocate()` |
| `radius` (m) | 500 … 6000, whole metres | 1800 | frontend `#fRad`, `addSite` (placeholder) |
| `count` | 1 … 80 | 12 | frontend `#fCnt`, `addSite` (placeholder) |
| `model` | an existing turbine class id | `g45` | frontend `addSite` |
| `layoutDir` (°) | 0 … 359, whole degrees | 270 | frontend `#fDir`, `addSite` |
| `color` | `#rrggbb` | next of `#36cfc0 #f2b350 #7aa2ff #ff7a90 #a3e635 #c084fc` | frontend `SITE_COLORS` |

- **Study region:** 89–93°E, 15.5–23°N (design §1). Outside it, the site still works and
  responses carry a warning.
- **Unknown keys are rejected** (422), so a typo like `radiusM` does not pass silently.

---

## 3. Endpoints

Errors shared by every endpoint here:

| Status | `error.code` | When |
|---|---|---|
| 401 | `NOT_AUTHENTICATED` / `TOKEN_EXPIRED` / `INVALID_TOKEN` | Missing, expired or bad access token. |
| 404 | `SITE_NOT_FOUND` | Unknown site id, **or a site that belongs to another user** (not 403, so ids are not revealed). |
| 422 | `VALIDATION_ERROR` | Invalid body or id. `details.fields` lists `{field, message, type}` per problem. A site id that is not a UUID also gives 422. |

### The site object

```json
{
  "id": "6f1c2a9e-…",
  "name": "Test Site",
  "lat": 21.5,
  "lon": 91.9,
  "radius": 1800,
  "count": 12,
  "model": "g45",
  "layoutDir": 270,
  "layoutAligned": false,
  "color": "#36cfc0",
  "layoutInfo": { "spacing": [4, 7], "placed": 12, "requested": 12, "relaxed": false },
  "turbines": [
    { "id": "T01", "lat": 21.492142594783456, "lon": 91.89020461363955, "manual": false, "outside": false },
    { "id": "T02", "lat": 21.49738086492782,  "lon": 91.89020461363955, "manual": false, "outside": false }
  ],
  "warnings": [],
  "createdAt": "2026-11-21T08:00:00.000000Z",
  "updatedAt": "2026-11-21T08:00:00.000000Z"
}
```

(The real `turbines` array has all 12.) The keys are the frontend's own site keys, so
Step 9 can put these objects straight into the browser's store.

| Field | Meaning |
|---|---|
| `count` | requested number of turbines |
| `layoutInfo.placed` | how many there are now (can be lower when they do not fit, or after a PUT) |
| `layoutInfo.spacing` | the `[crosswind, downwind]` spacing used, in rotor diameters |
| `turbines[].id` | label `T01`… (the frontend calls it `id`; the database column is `label`) |
| `turbines[].manual` | `true` = dragged by hand |
| `turbines[].outside` | `true` = farther from the centre than `radius` |
| `warnings` | `[{"code": "OUTSIDE_STUDY_REGION", "message": "…"}]` outside 89–93°E, 15.5–23°N, else `[]` |

### List Sites — `GET /api/v1/sites`

`200`: an array of site objects (oldest first), each with its turbines.

### Create Site — `POST /api/v1/sites`

```json
{ "name": "Test Site", "lat": 21.5, "lon": 91.9, "radius": 1800, "count": 12, "model": "g45", "layoutDir": 270 }
```

Only `lat` and `lon` are required (defaults in §2). `201`: the site object with its new layout.

| Status | `error.code` | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | Out-of-range value, empty name, unknown key, missing `lat`/`lon`. |
| 422 | `VALIDATION_ERROR` (`type: unknown_turbine_class`, `field: model`) | `model` is not a turbine class id. |

### Get Site — `GET /api/v1/sites/{id}`

`200`: the site object.

### Update Site — `PATCH /api/v1/sites/{id}`

Send only what changes. Keys: `name`, `lat`, `lon`, `radius`, `count`, `model`, `layoutDir`,
`layoutAligned`, `color`. `null` is rejected.

```json
{ "radius": 2400 }
```

`200`: the updated site object. See §2 for when the layout is regenerated.

### Delete Site — `DELETE /api/v1/sites/{id}`

`204`, no body. The turbines are deleted with the site.

### List Turbines — `GET /api/v1/sites/{id}/turbines`

`200`: the `turbines` array (T01 first).

### Replace Turbines — `PUT /api/v1/sites/{id}/turbines`

Replaces the whole list (for importing or syncing a layout edited elsewhere):

```json
[
  { "id": "T01", "lat": 21.5,  "lon": 91.9, "manual": true },
  { "id": "T02", "lat": 21.51, "lon": 91.9 }
]
```

- 0–80 items. Ids must be unique and look like `T01`…`T99`.
- `manual` defaults to `false`. `outside` is computed.
- `count` stays the same; `layoutInfo.placed` becomes the list length.

`200`: the new `turbines` array.

| Status | `error.code` | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` (`field: "1.id"`, `type: duplicate_turbine_id`) | The same id twice (the field names the second one's index). |
| 422 | `VALIDATION_ERROR` (`field: "0.id"`) | Id not in `T01`–`T99` form, or more than 80 items. |

### Generate Layout — `POST /api/v1/sites/{id}/layout/generate`

```json
{ "keepManual": false }
```

`keepManual: false` (or no body) is the browser's **Regenerate** button: every turbine is
replaced. `keepManual: true` keeps dragged turbines. `200`: the site object.

### Move Turbine — `PATCH /api/v1/sites/{id}/turbines/{label}`

A drag in the browser.

```json
{ "lat": 21.503, "lon": 91.905 }
```

`200`: the turbine, now `manual: true`, with `outside` recomputed. Moving outside the circle
is allowed (`outside: true`).

| Status | `error.code` | When |
|---|---|---|
| 404 | `TURBINE_NOT_FOUND` | No turbine with that label in this site (labels are case-sensitive). |

---

## 4. Manual test checklist

Do §1 first (restart, seed, Login). Run **Create Site** before the requests that use
`{{siteId}}`, and **Delete Site** last. For the error cases, edit the request body (or set
Auth to *No Auth*) and send it again.

| # | Do this in Postman | Expect |
|---|---|---|
| 1 | List Sites | 200; Cox's Bazar is there: lat 21.4347, lon 92.0053, `g62`, radius 3000, count 16, layoutDir 200, `placed` 16, `warnings` [] |
| 2 | List Sites with Auth set to *No Auth* | 401 `NOT_AUTHENTICATED` |
| 3 | Create Site | 201, 12 turbines `T01`–`T12`, `layoutInfo` `{spacing [4,7], placed 12, requested 12, relaxed false}`; `siteId` is saved |
| 4 | Create Site with body `{"lat": 21.5, "lon": 91.9}` | 201, name `New site`, radius 1800, count 12, `g45`, layoutDir 270 |
| 5 | Create Site with `lat` 0, `lon` 0 | 201 with `warnings[0].code` `OUTSIDE_STUDY_REGION` |
| 6 | Create Site with `radius` 400 | 422, `details.fields[0].field` = `radius` |
| 7 | Create Site with `model` `g99` | 422, field `model`, type `unknown_turbine_class` |
| 8 | Create Site with `radius` 500, `count` 80, `model` `g62` | 201, `placed` < 80, `relaxed` true, `spacing` [1.6, 2.2] |
| 9 | Move Turbine | 200, `T03` with `manual` true, `outside` false |
| 10 | Move Turbine with `lat` 21.56 (~6.7 km north) | 200, `manual` true, `outside` true |
| 11 | Generate Layout with `keepManual` true | 200, the moved turbine unchanged and `manual` true |
| 12 | Update Site (radius 2400) | 200, moved turbines still manual and in place; the others are re-placed |
| 13 | Generate Layout (`keepManual` false) | 200, no turbine has `manual` true |
| 14 | Move Turbine, then Update Site with `{"lat": 21.52}` | 200, `lat` 21.52, no turbine has `manual` true |
| 15 | Update Site with `{"radius": null}` | 422, field `radius` |
| 16 | Replace Turbines | 200, two turbines `T01` (manual) and `T02`; Get Site → `count` 12, `placed` 2 |
| 17 | Replace Turbines with two items both `T01` | 422, field `1.id`, type `duplicate_turbine_id` |
| 18 | Move Turbine with label `T99` in the URL | 404 `TURBINE_NOT_FOUND` |
| 19 | Get Site with id `00000000-0000-0000-0000-000000000000` | 404 `SITE_NOT_FOUND` |
| 20 | Delete Site, then Get Site and List Turbines | 204, then 404 `SITE_NOT_FOUND` for both |
| 21 | (terminal) run `seed-sites` again | `Already exists: Cox's Bazar (…). Nothing changed.` |

## 5. Automated tests

They use the local `aeolus_test` database, never Neon.

```powershell
docker compose run --rm api pytest tests/test_layout.py tests/test_sites_api.py tests/test_migrations.py
```

- `test_layout.py` checks the Python generator against `tests/fixtures/layout_js.json`
  (28 cases: Cox's Bazar, defaults, relaxed/too small, many directions and latitudes, and
  keep-manual flows). Node generated that file by running the frontend's own `Geo` and
  `generateLayout`. A test also fails if that code in `AeolusAi.html` changes after the
  fixture was made.
- To regenerate the fixture and `app/physics/js_trig.py` (host, Node 18+):

  ```powershell
  node tests/fixtures/make_layout_fixture.mjs
  ```

  `--sweep <file>` also writes a 1 080-case direction sweep for a one-off check (not
  committed). It matched bit for bit when Step 3 was built.

## 6. Code map

| Layer | File |
|---|---|
| Routes | `app/api/routers/sites.py` |
| Logic (ownership, regenerate rules, PUT/drag, seed, warnings) | `app/services/site_service.py` |
| Layout generator (pure) | `app/physics/layout.py` |
| Haversine distance + local frame (pure) | `app/physics/geo.py` |
| V8 sin/cos table (generated) | `app/physics/js_trig.py` |
| Request/response schemas, limits, defaults | `app/schemas/sites.py` |
| Tables `sites`, `turbines` | `app/models/site.py`, migration `0004` |
| Seed command | `app/cli.py` (`seed-sites`) |
| JS parity fixture + generator | `tests/fixtures/layout_js.json`, `tests/fixtures/make_layout_fixture.mjs` |
