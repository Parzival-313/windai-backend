# Demand response API

Base path `/api/v1/demand`. Public, no sign-in. Power is in MW per hour of the day (24 values, Bangladesh time).

| Method | Path | What it does |
|---|---|---|
| GET | `/days` | Days that can be replayed, and suggested ones |
| GET | `/assumptions` | Flexible loads, fuel costs, programme cost and tariffs, each with its source |
| GET | `/backtest` | The one-year test: this plan, the fixed rule, one timetable a month, plain forecasts (yesterday, 7-day average) and perfect foresight on the same days; also other sizes of the groups, months, and how often a rule failed on the real day |
| GET | `/wind-backtest` | The test year with new wind at sea: five cases, months, ranges, money, data check, the nine safety tests on every day, the power cuts avoided if oil plants have no spare power (`noSpareOilGwh`), and a plan made at 8 pm (`madeAtEight`) |
| GET | `/drills` | Nine safety tests, run on the server at that moment |
| POST | `/plan` | Plan one day |
| POST | `/plan/csv` | The same plan as a table |
| POST | `/plan/event` | The same plan as an event in the shape of OpenADR 3, signed. The shape is not certified |
| POST | `/plan/verify` | Is this event unchanged since we signed it? |

## POST /plan

```json
{ "day": "2026-10-12", "irrigation": 500, "rickshaws": 250, "cooling": 150, "industry": 150, "windMw": 1000,
  "maxAddedMw": 900, "blockedHours": [3, 4] }
```

All fields are optional. Leave out `day` to plan today from the live log. A load outside its season is ignored.

Main fields of the answer: `usage` (null for today), `forecast`, `forecastLow`, `forecastHigh`, `change` (what the plan
adds or removes), `loads`, `checks`, `savings`, `forecastErrorPct`, and `planId`. The same input gives the same `planId`.

`windMw` (0 to 1,000) is new wind at the best places of the Sea Atlas, in steps of its build order. `maxAddedMw` (0 to 900) caps
the load added in one hour; 0 is the stop button and moves nothing. `blockedHours` are hours in which nothing may be added.

If yesterday's data looks strange, the answer has `needsPerson: true` and no `signature`, and `/plan/csv` and `/plan/event` answer
409 `DATA_NOT_CHECKED`. Send `dataChecked: true` after a person has looked at it.

Errors: 404 for a day that is not in the log, 422 for bad input, 503 `LIVE_LOG_UNAVAILABLE` when the live log cannot be read.

The API gives advice only. It has no connection to any equipment.

New in the year tests: `weekMapePct` (forecast error of the 7-day average), `methods.betterRule` (the best simple rule we tried, chosen afterwards) and `highestHourMw` (the one highest hour of the year: before, with wind, with wind and plan). In a plan, `savings.planAdds` is what the plan adds after the wind has been counted.
