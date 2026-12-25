# Site design — `/api/v1/site-design`

What the AI assistant uses to **suggest** sites and **create** new ones: "create the best site
in the Bay of Bengal", "make Cox's Bazar use g62 turbines", "merge these two sites", "delete
the site you made". The same actions are chat tools (`app/services/design_tools.py`); Step 3
adds them to the MCP server and the handoff agents.

**Rules (decided 2026-12-18).** The assistant never edits or deletes an existing site:

| The user asks to… | What happens |
|---|---|
| create a site / the best site in a region | a NEW site, `origin = "assistant"` |
| edit a site | a NEW site copied from it with the changes (a *variant*); the source is untouched |
| merge sites | a NEW site holding all their turbines; the sources are kept |
| delete a site | a *proposal*; only `POST /proposals/apply` deletes, and only an assistant site |

The user's own sites (`origin = "user"`) and the CLI's sample sites (`"seed"`) can never be
changed or deleted by the assistant (`403 SITE_PROTECTED`). New sites are created at once,
without an Apply step, because creating harms nothing.

**How the best place is found.** `app/data/study_grid.csv` holds every ~5 km sea cell inside
Bangladesh's gazetted waters (3,615 cells): ERA5 wind at 100 m, GEBCO depth, distance to the
coast and the sea borders, past cyclones. A search rules out unsuitable cells, ranks the rest in
memory (well under a second) and returns alternatives at least 25 km apart. Rebuild it offline
with `scripts/build_study_grid.py`; the method and sources are in that file and in
`study_grid.json`. Wind detail is about 28 km, so neighbouring cells differ in depth and distance
more than in wind. `dataNote` says what is not checked (seabed, shipping, grid connection, …).

**Wind of a site.** A site at sea takes its grid cell's wind (`matchedReference` code
`grid_<lat>_<lon>`). On land, or within 5 km of a reference point, the nearest reference point is
used as before.

| Endpoint | Postman request | Auth |
|---|---|---|
| `GET /api/v1/site-design/regions` | List Regions | Bearer |
| `GET /api/v1/site-design/suggestions` | Suggest Locations | Bearer |
| `GET /api/v1/site-design/check` | Check Location | Bearer |
| `GET /api/v1/site-design/sites/{id}/suggestions` | Suggest Site Changes | Bearer |
| `POST /api/v1/site-design/sites` | Create Design Site | Bearer |
| `POST /api/v1/site-design/best-site` | Create Best Site | Bearer |
| `POST /api/v1/site-design/sites/{id}/variant` | Create Variant | Bearer |
| `POST /api/v1/site-design/merge` | Merge Sites | Bearer |
| `POST /api/v1/site-design/sites/{id}/delete-proposal` | Propose Delete | Bearer |
| `POST /api/v1/site-design/proposals/apply` | Apply Proposal | Bearer |

Postman: folder **Site Design**, scenario requests in **Site Design Tests (temporary)** (removed once you say testing is done).

---

## 1. Before you start

1. **Migration `0006`** adds `sites.origin`, `sites.derived_from` and `sites.ai_note`. The API
   runs `alembic upgrade head` on start; `docker compose exec api alembic current` should print
   `0006 (head)`. Existing sites become `user`, the ten sample sites (by name) become `seed`.
2. **Seed the sample sites** if you have not: `docker compose exec api python -m app.cli seed-sites`.
3. **Log in** (Authentication → Login).

## 2. Concepts

- **`origin`** on every site (`SiteOut`): `user`, `seed` or `assistant`. Also `derivedFrom`
  (source site ids of a variant or merge) and `aiNote` (why the assistant made it).
- **Where**: a region (`bay_of_bengal` = all of the sea, `chittagong_coast`, `southern_tip`,
  `bangladesh`), or around `near` (a coastal place or one of your sites) or `lat`+`lon`, within
  `withinKm` (60).
- **Limits**: `maxDepthM` (50; up to 1000 for floating turbines), `minDepthM` (5), `minCoastKm` (5), `maxCoastKm`.
  Always applied: at least 5 m deep, 10 km from the sea borders, outside a caution zone next to
  the Sundarbans.
- **`priority`**: `balanced` (within 5 % of the best energy, nearest the coast first), `energy`,
  or `near_shore` / `shallow` / `fewer_cyclones` (within 15 % of the best energy).
- **Metrics** for "best": `physics_cf` (default, conservative), `corrected_cf` (ML upper range),
  `mean_ws_ms`, `physics_aep_mwh` (the default when only a budget is given). Without `model`, each candidate gets its best turbine class.
- **Targets**: `targetMw` rounds the turbine count up (at least that capacity); `budgetBdt`
  rounds it down (build cost never over it). Both can be combined; `targetMw` with `count` is
  refused. Cost = MW × `capexBdtPerMw`, by default the illustrative value in
  `financial_assumptions.json` (not market data). `422` when no turbine class can meet them.
- **Auto layout**: without `layoutDir` a new site faces the local dominant
  wind; without `radius` the radius grows (250 m steps) until every turbine fits at the standard
  4 × 7 rotor-diameter spacing (`layoutInfo.relaxed = false`).
- **Merge**: every turbine keeps its exact position (`manual = true`); the centre is their
  centroid and the radius covers them all. One turbine class for the result: `model` is
  required when the sources differ. Limits: 80 turbines, 6000 m radius.
- **Proposal**: a signed token (the API's JWT secret, `type = site_proposal`, its own audience,
  30 minutes, bound to the user and the site). It is not an access token and an access token
  is not a proposal.
- **Limit**: 50 assistant sites per user (`409 AI_SITE_LIMIT`).

## 3. Endpoints

### `POST /try` (public)

The search behind the site finder on `/docs`. No sign-in, saves nothing, reads nobody's sites. 240 requests a minute per visitor.

```json
{ "targetMw": 100, "priority": "balanced", "maxDepthM": 50, "capexBdtPerMw": 238000000, "tariffBdtPerMwh": 14700 }
```

All fields are optional; these are the defaults. `priority`: `balanced`, `energy`, `near_shore`, `shallow`, `fewer_cyclones`.
The default prices are what the Cox's Bazar plant on land was paid, not sea prices. The answer holds `searched`, `suitable`,
`excluded` and three `places`, each with `yield` (physics, AI and its range), `monthMs`, `costBdt` and `money` (cost per unit, IRR).

### `POST /plant` (public)
One virtual wind plant: `lat`, `lon`, turbine class and count in; layout, energy with its range, cost, nine money cases and the
break-even price out. Saves nothing. 240 calls a minute. 422 on land, in the Sundarbans or outside the data.

### `GET /suggestions`
Query: the search fields above, `metric`, `model`, `count` (1–80), `targetMw`,
`budgetBdt`, `capexBdtPerMw`, `limit` (1–10).
Response `SuggestionsOut`: `region`, `metric`, `candidates[]` (`rank`, `code`, `name`, `lat`,
`lon`, `turbineClassId`, `suggestedCount`, `suggestedLayoutDir`, `metrics`,
`depthM`, `coastKm`, `cyclones`, `notes`, `existingSiteNearby`), `search` (cells checked,
suitable, ruled out per reason, how they were ranked, the best reference point to compare),
`dataNote`, `disclaimer`. Saves nothing. `422` for an unknown region or place, or when nothing
fits (the message says which limit to relax).

### `GET /check`
Query: `near`, or `lat` and `lon`. Response `LocationCheckOut`: `atSea`, `problems[]`, `depthM`,
`coastKm`, `cyclones`, `metrics` (best class, 20 turbines; `null` outside Bangladesh),
`betterThanPctOfSuitableCells`.

### `GET /sites/{id}/suggestions`
Other turbine classes at the same place, and better sea locations within 60 km (same class
and count), each with `physicsAepChangePct`. Saves nothing. `404 SITE_NOT_FOUND`.

### `POST /sites` · `POST /best-site` · `POST /sites/{id}/variant` · `POST /merge` → `201`
Bodies (camelCase, unknown keys rejected):
- `/sites`: `lat`, `lon` (required), `model` (g36), `count` (20), `radius`, `layoutDir`, `name`, `note`.
- `/best-site`: the search fields above, `metric`, `model`, `count`, `targetMw`, `budgetBdt`, `capexBdtPerMw`,
  `name` (all optional).
- `/variant`: any of `lat`, `lon`, `model`, `count`, `radius`, `layoutDir`, `name`, `note`;
  none = an exact copy (dragged turbines included).
- `/merge`: `siteIds` (2–5), `model`, `name`, `note`.

Response `DesignResultOut`: `action` (`created`/`variant`/`merged`), `site` (a full `SiteOut`),
`metrics` (physics and ML yield of the new site), `comparedTo` (the sources' metrics),
`warnings` (e.g. a site of yours within 3 km, turbines that did not fit, overlapping merged
turbines), `note`, `disclaimer`.
Errors: `404` source not found, `422` validation / `MERGE_NOT_POSSIBLE`, `409 AI_SITE_LIMIT`.

### `POST /sites/{id}/delete-proposal` → `ProposalOut`
`proposalId`, `action` (`delete_site`), `siteId`, `siteName`, `expiresAt`, `message`.
`403 SITE_PROTECTED` for a user or seed site. Nothing is deleted.

### `POST /proposals/apply` · body `{"proposalId": "…"}` → `ApplyOut`
Deletes the site. `400 PROPOSAL_INVALID` / `PROPOSAL_EXPIRED`, `403` another user's proposal,
`404` already gone.

## 4. Chat tools and the stream

The assistant (`/api/v1/chat/stream`) has `suggest_site_locations`, `check_location`, `suggest_site_changes`,
`create_best_site`, `create_site`, `create_site_variant`, `merge_sites`, `propose_delete_site`.
A site argument is an id or a name ("Cox Bazar" finds "Cox's Bazar").

When a tool creates a site or a proposal, the stream sends one extra frame **for the app**:

```
data: {"type": "site_action", "action": {"type": "site_created", "action": "created", "site": {…SiteOut…}, "note": "…", "warnings": […]}}
data: {"type": "site_action", "action": {"type": "delete_proposal", "proposalId": "…", "siteId": "…", "siteName": "…", "expiresAt": "…", "message": "…"}}
```

The model never sees that frame's content (no turbine lists, no proposal token).

## 5. Manual test checklist

- [ ] Suggest Locations: Hatiya Island first (g62), no Sirajganj, `existingSiteNearby` set.
- [ ] Create Best Site → `201`, `origin` assistant, `layoutInfo.relaxed` false.
- [ ] Create Variant of a sample site → new id, `derivedFrom` = the source; Get Site on the
      source is unchanged.
- [ ] Merge two nearby assistant sites with different classes → `422 classes_differ`; with
      `model` → `201`, all turbine positions kept. Merge Teknaf + Sirajganj → `MERGE_NOT_POSSIBLE`.
- [ ] Propose Delete on a sample site → `403 SITE_PROTECTED`; on an assistant site → proposal;
      Get Site still `200`; Apply → `200`; Get Site → `404`.
- [ ] Chat: "Create the best site in the Bay of Bengal" → a `site_action` frame, a new site.

## 6. Tests

```powershell
docker compose run --rm api pytest tests/test_site_design.py -q
```

## 7. Code map

| File | What |
|---|---|
| `app/services/site_design_service.py` | rules, suggestions, create / variant / merge, proposals |
| `app/services/design_tools.py` | tool schemas, executor, `site_action` split (chat, agents, MCP) |
| `app/api/routers/site_design.py` | REST routes |
| `app/schemas/site_design.py` | request / response models |
| `app/services/chat_service.py` | tools added to the assistant, `site_action` SSE frame |
| `alembic/versions/20261218_0006_site_origin.py` | `origin`, `derived_from`, `ai_note` |

## 8. More assistant tools and dashboard control (part 2, 2026-12-18)

`app/services/assistant_tools.py` adds three chat tools:

| Tool | What |
|---|---|
| `get_financials` | LCOE, NPV, IRR (BDT, illustrative) for physics and ML yield; optional `capex_bdt_per_mw`, `tariff_bdt_per_mwh`, `discount_rate` |
| `get_forecast` | next 24/48/72 h wind and energy (Open-Meteo), compacted |
| `dashboard_action` | `show_view` (2d, 3d, wind_map), `select_site`, `open_panel`, `set_basemap`, `fly_to`, `show_region`, `set_terrain`, `set_orbit`, `set_theme` |

`dashboard_action` changes only what the user sees. The server validates the arguments (a site
must be the user's) and the stream sends `data: {"type": "ui_action", "action": {...}}`, which
the browser carries out. The request may carry the current dashboard state
(`"dashboard": {"view", "panel", "basemap", "theme"}`), which goes into the system prompt.

**Typed commands without the AI** (`frontend/js/features/dashboard-commands.js`): `2D`, `3D`,
`wind map`, `select <site>`, `open finance`, `satellite`, `terrain on`, `go to 21.45, 91.98`,
`start orbit`, `dark mode`, `help`… run in the browser before anything is sent to the AI, so they
work signed out and when the model quota is used up. Anything else goes to the AI.

**Frontend site actions:** a `site_created` frame adds the new site to the dashboard and selects
it (tagged **AI** in the site list; sample sites are tagged **Sample**); a `delete_proposal`
frame shows an Apply / Discard card that calls `POST /site-design/proposals/apply`.

**Model fallback:** Groq `413` (request over this model's tokens-per-minute limit) and a
malformed tool call in the stream (e.g. a tool name that does not exist) now move to the next
model; after answer text has started, the next model continues in a new paragraph.

Tests: `tests/test_assistant_tools.py`, frontend `npm test` (in `frontend/`).

## 9. MCP tools and the design agent (part 3, 2026-12-18)

The same rules reach every AI client: all paths call `design_tools.execute`.

**MCP** (`/mcp`, Bearer token; now **14 tools**): `suggest_site_locations`, `check_location`, `suggest_site_changes`
(read-only), `create_best_site`, `create_site_variant`, `merge_sites` (create new sites,
`origin: assistant`), `propose_delete_site` (proposal only). There is **no MCP tool that applies a
proposal**: the user applies it in the app or with `POST /proposals/apply`. Results use the MCP
convention `status: "ok"`; a proposal also carries `proposed_only: true`, `proposal_id`,
`expires_at` and `how_to_apply`. Errors are tool errors whose text starts with the code
(`SITE_PROTECTED`, `MERGE_NOT_POSSIBLE`, …). `create_site` called from an MCP client is now marked
`origin: assistant` too (it is an AI client), so the assistant may later propose deleting it.
Sites are given as `site_id` or `site_name` (as for `get_site_resource`); `merge_sites` takes
`site_ids`, a list of ids or names.

**Handoff agents** (`POST /api/v1/chat/handoff`): new specialist `design_agent` with `list_sites`,
`suggest_locations`, `check_location`, `suggest_site_changes`, `create_best_site`, `create_site_variant`,
`merge_sites`, `propose_delete_site` (ToolBox functions in `app/agents/tools.py`). The response has
a new field `site_actions`: the `site_action` payloads (`site_created`, `delete_proposal`), taken
out of the tool results before the model sees them, as in the chat stream.

Manual test: Postman `Site Design / Site Design Tests (temporary)`, requests `MCP - …` and
`Handoff - Design Agent` (real Groq); MCP Inspector: `docs/postman/MCP_INSPECTOR_GUIDE.md`, last
section.

```powershell
docker compose run --rm api pytest tests/test_mcp_site_design.py tests/test_agents.py
```

| File | What |
|---|---|
| `app/mcp_server.py` | seven MCP tools (`_design_call`) |
| `app/agents/tools.py` | ToolBox design functions; `site_action` → `RunRecord.actions` |
| `app/agents/handoff_agent.py` | `design_agent`, triage route, `HandoffOut.site_actions` |

