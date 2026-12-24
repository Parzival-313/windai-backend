# Insights API: AI insight, site score, opportunity map

Used by the AI copilot (left column), the Finance tab, the report and its PDF. All need a Bearer token.

| Endpoint | What it returns |
|---|---|
| `POST /api/v1/sites/{id}/insight` | Headline, up to 3 points and one next step about a topic |
| `GET /api/v1/sites/{id}/score` | Score 0-100 of one site and its parts |
| `GET /api/v1/site-design/scores` | The same for all your sites, best first |
| `GET /api/v1/site-design/heatmap` | Opportunity of all 3,615 sea cells (parallel lists) |

## Insight
Body: `{"topic": "overview" | "wind" | "yield" | "finance" | "layout", "assumptions": {...}}`. `assumptions`
is optional, for `finance`, with the fields of the financial API (snake_case).

- The server calculates the facts; the model only words them. A reply with a number that is not in the
  facts, a field name or a reliability claim is rejected and asked again once. After that, or without a
  model, `source` is `calculated` and the text comes straight from the facts.
- AI answers are kept in Redis for 24 hours. The key covers every fact, so an edited site gets a new one.
- Limit: 60 requests a minute. Errors: 401, 404 `SITE_NOT_FOUND`, 422, 429.

## Score
Weights: wind 35, economics 30, sea depth 10, distance to coast 10, cyclone history 10, turbine spacing 5.
Parts without data (`score: null`) are left out of the mean. A site at sea in a ruled-out place gets at most 40.
It ranks places for a first look; the weights are a design choice, not a standard.

## Opportunity map
`opportunity` is the share of suitable cells with less conservative energy (0-100), `null` where a cell is
ruled out by the default checks (depth 5-50 m, 5 km from the coast, sea borders, Sundarbans).

```powershell
docker compose run --rm api pytest tests/test_insights.py
```

| File | What |
|---|---|
| `app/services/insight_service.py` | Facts, number check, score, map |
| `app/api/routers/insights.py`, `app/schemas/insight.py` | Routes and shapes |
