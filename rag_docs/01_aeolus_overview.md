# Aeolus AI: overview

Aeolus AI (short: AEOLUS) is a screening-level wind resource and energy assessment backend for Bangladesh. It helps engineers and planners rapidly evaluate candidate onshore, coastal, and offshore wind farm sites before commissioning bankable field campaigns.

## Study Region and Screening Workflow

- **Primary Study Region:** `89–93°E, 15.5–23°N` (coastal and Bay of Bengal corridor of Bangladesh). Locations outside this box (such as `Sirajganj` at `24.45°N`) remain supported and receive an `OUTSIDE_STUDY_REGION` warning.
- **Step 1 — Site & Turbine Layout:** Users define a circular site boundary (`lat`, `lon`, `radius_m`), select a turbine class (`g36`, `g45`, or `g62`), and place turbines aligned with wind direction (`layout_dir_deg`).
- **Step 2 — Wind Resource Matching:** A site at sea takes the wind of its ~5 km study-area grid cell; a site on land, or within 5 km of a reference point, takes the nearest ERA5 reference point (`GET /api/v1/sites/{id}/resource`) via geodesic distance.
- **Step 3 — Conservative Physics Yield:** Computes Annual Energy Production (`physics_aep_mwh`) and capacity factor (`physics_cf`) from the Weibull wind speed distribution and turbine power curve (`GET /api/v1/sites/{id}/yield`).
- **Step 4 — AI Upper-Range Scenario:** Applies a log-linear correction learned from 30 US wind farms (`GET /api/v1/sites/{id}/yield/ml`), always paired with the conservative physics baseline and extrapolation warnings.
- **Step 5 — AI Summary & Site-Aware Chat:** Summarizes verified site metrics in English (`en`) or Bangla (`bn`) (`POST /api/v1/sites/{id}/summary`) and answers questions using tool calling plus RAG documentation retrieval (`POST /api/v1/chat`, `POST /api/v1/chat/stream`).

## Mandatory Disclaimer

Every resource, physics yield, AI yield, and AI summary response carries the mandatory disclaimer:

`demo screening data, not bankable`

## AI Sea Atlas

The AI Sea Atlas is a saved analysis of Bangladesh's whole sea area, 3,615 areas of about 5 km. It was calculated once from 19 years of hourly ERA5 wind (2000-2018), GEBCO sea depth and IBTrACS cyclone tracks, so it opens at once. It has five maps:

- Zones: the AI grouped alike sea areas into six zones by wind, monsoon strength, depth, distance to the coast and storms (k-means clustering).
- Build plan: a suggested order for farms of 100 MW each, up to 10 GW. Each step takes the place with the best energy after a deduction for distance and storms, and prefers places that blow while the farms already chosen are calm.
- Wind calendar: the average wind of every month.
- Wind partners: when one place is calm (under 4 m/s), how often another place has a working wind (6 m/s or more). It helps to pick farms that support each other.
- Limits: the main reason an area is ruled out, such as deep water, the shore, a sea border or the Sundarbans.

The build plan is a screening idea, not an official plan. It does not check shipping lanes, fishing, seabed soil or the grid connection.
