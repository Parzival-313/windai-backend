# AEOLUS (WindAI) Platform Overview

AEOLUS is a screening-level wind resource and energy assessment backend for Bangladesh. It helps engineers and planners rapidly evaluate candidate onshore, coastal, and offshore wind farm sites before commissioning bankable field campaigns.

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
