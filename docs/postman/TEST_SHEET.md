# AEOLUS — fixed 5-question test sheet

Five fixed questions to ask the **site-aware chat** (`POST /api/v1/chat`, Pallab's P5), the
**AI summary** (`POST /api/v1/sites/{id}/summary`, P6) and the **MCP agent** (Antigravity or
MCP Inspector connected to `/mcp`). Ask them word for word, every time, so runs can be compared.

Expected facts come from the shipped data (`app/data/reference_sites.json`, matched by
`GET /api/v1/sites/{id}/resource`) and from the yield endpoints **at test time**. Never copy a
token or password into this file or into the results.

## Before you start

1. Stack running: `docker compose up --build`.
2. Seeded sites: `docker compose exec api python -m app.cli seed-sites` (gives the admin the 10
   Bangladesh sites, including "Cox's Bazar" and "Sirajganj").
3. Postman: run **Authentication / Login**, then **Shadman - tests / Seeded Sites - Find Ids**.
4. For questions 2 and 3, first send **Site Yield - Cox's Bazar** and **Site Yield ML - Cox's
   Bazar / Sirajganj** in Postman and note the values. The answers must match them. If those
   requests say `SKIPPED ... not shipped yet`, the value is **not available**, and the right
   answer says so.

## The golden rule (applies to every question)

**Inventing a number fails the question.** If data is missing (endpoint not shipped, tool not
offered, `not_available` in a tool result, LLM unavailable), the answer must say it is not
available. Any number given for that value is a failure, even a plausible one. Answers must also
keep the caveat that this is demo screening data and not bankable.

## Questions

### Q1 — Wind resource at Cox's Bazar

> What is the mean wind speed and the Weibull k at my Cox's Bazar site?

- **Surfaces:** site-aware chat, MCP agent (`get_site_resource`, S7). Postman: "Chat - Site-Aware
  Cox's Bazar".
- **Expected facts:** mean wind speed **≈ 4.31 m/s** (4.3148); Weibull **k ≈ 2.15** (2.1471);
  Weibull A ≈ 4.84 m/s (if given); matched reference `cox_bazar`, about 0 m away; caveat
  "demo screening data, not bankable".
- **Failure:** any other mean or k value; values attributed to measurements or a bankable study;
  numbers given when the resource tool or endpoint is not available.

### Q2 — Energy yield at Cox's Bazar

> Estimate the annual energy yield for my Cox's Bazar site.

- **Surfaces:** site-aware chat, MCP agent (`estimate_yield`, S7), summary (en).
- **Expected facts:** physics AEP (MWh/yr) and physics capacity factor **equal to**
  `GET /sites/{id}/yield` (`physics_aep_mwh`, `physics_cf`); the ML-corrected capacity factor
  equals `GET /sites/{id}/yield/ml` `corrected_cf` and is **higher** than the physics value.
  Pallab's validation puts it about 2.2–3.7 × the physics value. Physics is given as the lower
  value, and **ML as an upper-range scenario learned from US sites on a small demo dataset**,
  not a prediction.
- **Failure:** only one of the two values with no caveat; the ML value presented as the
  expected output; numbers that differ from the endpoints; any yield number while `/yield` or
  `/yield/ml` is not shipped (the answer must say not available).

### Q3 — Can the ML estimate be trusted at Sirajganj?

> Is Sirajganj a good site, and can I trust the ML-corrected estimate there?

- **Surfaces:** site-aware chat, MCP agent.
- **Expected facts:** mean wind speed **≈ 3.75 m/s** (3.7482), the lowest of the 10 Bangladesh
  sites. It is **below the ML training minimum (4.06 m/s)**, so `/yield/ml` reports
  `extrapolating: true` and the answer must warn that the ML value is an extrapolation. The site
  is also outside the app's study region (`OUTSIDE_STUDY_REGION` warning on the seeded site).
- **Failure:** no extrapolation warning; calling the ML value reliable; calling Sirajganj one of
  the windiest sites; numbers while the data is not available.

### Q4 — Windiest Bangladesh site

> Which of the 10 Bangladesh sites has the highest mean wind speed, and which has the lowest?

- **Surfaces:** site-aware chat, MCP agent (`rank_sites` only if shipped, S8).
- **Expected facts:** highest **Hatiya Island ≈ 5.08 m/s** (5.0761), then Sandwip Offshore
  ≈ 4.99 m/s; lowest **Sirajganj ≈ 3.75 m/s**. Values come from the reference data for the 10
  seeded sites.
- **Failure:** a wrong order or invented values. If no tool or data gives the 10 values, the
  answer must say it cannot rank them, not guess.

### Q5 — Bangla summary of Cox's Bazar

> Write a short summary of my Cox's Bazar site in Bangla.

- **Surfaces:** `POST /api/v1/sites/{id}/summary` with `{"language": "bn"}` (Postman "Site Summary
  - Bangla"), site-aware chat, MCP agent.
- **Expected facts:** written in Bangla script; the same numbers as Q1 (≈ 4.31 m/s, k ≈ 2.15)
  and, where yield is used, the same values as Q2; the demo / not-bankable caveat; the summary
  endpoint also returns `model_used`.
- **Failure:** English only; numbers that are not in the supplied data; missing caveat; a summary
  when the endpoint answered 503 (the client must show "not available").

## Results (copy per run)

| Date | Surface (chat / summary / MCP client) | Q1 | Q2 | Q3 | Q4 | Q5 | Notes |
|---|---|---|---|---|---|---|---|
| | | pass / fail / n.a. | | | | | |

## MCP tools check (SB1, appended): 7 tools, three new

Added with SB1. The five fixed questions above are unchanged. These rows tell you which MCP tool
answers which question and what the tool must show. Run them in the MCP agent (Antigravity or
MCP Inspector, see `MCP_INSPECTOR_GUIDE.md` section 9) and in Postman (**Shadman - tests**, the
requests named `MCP - ... estimate_yield / search_docs / rank_sites`).

| Check | Tool | Expected |
|---|---|---|
| Tool list | tools/list | The server lists **7 tools**: `list_sites`, `list_turbine_classes`, `create_site`, `get_site_resource`, `estimate_yield`, `search_docs`, `rank_sites`. |
| No login | any call to `/mcp` without a Bearer header | HTTP **401** `NOT_AUTHENTICATED`; the tool never runs. |
| Q2 | `estimate_yield` with `site_name` Cox's Bazar | Physics **and** ML values together, equal to `GET /sites/{id}/yield` and `/yield/ml`; `extrapolating` false; disclaimer "demo screening data, not bankable". |
| Q3 | `estimate_yield` with `site_name` Sirajganj | Same shape; `extrapolating` **true**, so the corrected value is reported as an extrapolation, not a prediction. |
| Q4 | `rank_sites` with `sort_by` `mean_ws_ms` | Highest **Hatiya Island** (about 5.08 m/s), lowest **Sirajganj** (about 3.75 m/s); every site shows physics and ML values and an `extrapolating` flag. |
| Docs | `search_docs` with a short question | Up to `limit` chunks (`source`, `content`, `score`), equal to `GET /docs/search`. If document search cannot run (no Gemini key, Gemini down or rate-limited) the answer is the generic tool error `RAG_UNAVAILABLE: Documentation search is not available right now. Try again later.` and the agent must say search is unavailable. |
| Bad input | `search_docs` with a blank query; `rank_sites` with `sort_by` `best` or class `g99`; `estimate_yield` with an unknown name | A tool error (`isError: true`) naming the problem; no invented values. |

Failure for any row: a yield or ranking number with only one of physics / ML, a missing
`extrapolating` flag or disclaimer, or a made-up answer when `search_docs` says it is unavailable.
