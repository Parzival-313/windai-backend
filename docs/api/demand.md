# Demand response API

Base path `/api/v1/demand`. Everything is public except deciding: that needs an admin account. Power is in MW per hour of the day (24 values, Bangladesh time).

| Method | Path | What it does |
|---|---|---|
| GET | `/days` | Days that can be replayed, and suggested ones |
| GET | `/assumptions` | Flexible loads, fuel costs, programme cost and tariffs, each with its source |
| GET | `/backtest` | The one-year test: this plan, the fixed rule, one timetable a month, plain forecasts (yesterday, 7-day average) and perfect foresight on the same days; also other sizes of the groups, months, and how often a rule failed on the real day |
| GET | `/wind-backtest` | The test year with new wind at sea: five cases, months, ranges, money, data check, the nine safety tests on every day, the power cuts avoided if oil plants have no spare power (`noSpareOilGwh`), and a plan made at 8 pm (`madeAtEight`) |
| GET | `/drills?day=2026-09-23` | Nine safety tests on that day, run on the server at that moment. Without `day`: 30 August |
| POST | `/plan` | Plan one day |
| POST | `/plan/csv` | The same plan as a table |
| POST | `/plan/event` | The same plan as an event in the shape of OpenADR 3, signed. The shape is not certified |
| POST | `/plan/verify` | Send a plan back: `genuine` (made here, unchanged), `approved` (by an operator, and plans are not stopped), `expired` |
| GET | `/sealed` | Forecasts written down before their day, marked against the grid's log: `missPct` so far, `yesterdayMissPct`, `unchanged` (the fingerprint fits), `beforeTheDay` |
| GET | `/decisions` | The decision log: the last 20 rows without names, `stopped`, and `unchanged` (every seal fits) |
| POST | `/decisions` | Admin only. `{"decision": "approved", "plan": {…}}` |

## POST /plan

```json
{ "day": "2026-10-12", "irrigation": 500, "rickshaws": 250, "cooling": 150, "industry": 150, "windMw": 1000,
  "maxAddedMw": 900, "blockedHours": [3, 4], "careful": false }
```

All fields are optional. Leave out `day` to plan today from the live log. A load outside its season is ignored.

Main fields of the answer: `usage` (null for today), `forecast`, `forecastLow`, `forecastHigh`, `change` (what the plan
adds or removes), `loads`, `checks`, `savings`, `forecastErrorPct`, and `planId`. The same input gives the same `planId`.

`windMw` (0 to 1,000) is new wind at the best places of the Sea Atlas, in steps of its build order. `maxAddedMw` (0 to 900) caps
the load added in one hour; 0 is the stop button and moves nothing. `blockedHours` are hours in which nothing may be added.

If yesterday's data looks strange, the answer has `needsPerson: true` and no `signature`, and `/plan/csv` and `/plan/event` answer
409 `DATA_NOT_CHECKED`, until an operator sends the decision `data_checked` for that day. If the strange data changes, it must be
looked at again. What a visitor claims in the request does not count.

`careful: true` adds nothing in hours that had power cuts the day before. After a day with cuts in all hours it moves nothing.

`validUntil` is midnight at the end of the plan's day, and it is part of the signed text. Both files say in words that the plan is a
simulation, whether an operator approved it, and until when it is valid; an event that nobody approved has `-NOT-APPROVED` in its name.

## POST /meter

One site instead of the whole country. Nothing is stored.

```json
{ "text": "time,kwh\n2026-11-01 00:00,125.5\n...", "name": "Our factory", "unit": "kwh", "sharePct": 10,
  "tariff": "industry", "anyHour": false, "day": "2026-12-01" }
```

`text` is a file with a time and a value in each row: every 15, 30 or 60 minutes, separated by comma, semicolon or tab, at least 35
days without a long gap (up to 3 hours are filled), at most 2 MB. Leave it out to use an `example`: `business` (default) or `steel`.
`unit` is `kwh` per row or average `kw`. `sharePct` is the part of the use from 5 pm to 11 pm that can move. `tariff` is `industry`,
`office`, `charging` or `pumps`. `anyHour` allows hours in which the site is usually quiet. `day` is one tested day to show. Nothing is ever
added from 5 pm to 11 pm (high price) or from 11 pm to 3 am (the country is short of power).

The answer: `forecasts` (how far each of five ways missed on this site), `day` (usage, forecast, change, limit), `next` (the plan for the
day after the file; no change if `needsPerson`), `checks`, and `savings` (bill, saved, our price, what is left, days on which the plan pushes the site above its
own limit). Every plan is made only from the days before it. `filledHours` says how many missing hours were filled in (more than 5 % is
refused). Errors: 422 `METER_FILE` with the reason in plain words: unclear numbers such as `1,234`, more than two columns, values that
only go up (a meter reading, not a use), no use after the first four weeks.

`GET /meter/test` gives the results on 45 meters the AI had never seen, `GET /meter/example.csv` a file to try.
Training: `python scripts/train_meter_model.py <folder>` (needs scikit-learn; the app does not).

## POST /decisions

`decision` is `approved`, `rejected`, `data_checked` (each with `plan`, the same fields as `/plan`), `stopped` or `started` (without
`plan`). The server makes the plan again; it does not trust a copy. While plans are stopped nothing can be approved and no file is
given out; the simulation on the screen goes on. Errors: 401, 403 `ADMIN_ONLY`, 409 `PLANS_STOPPED`, `DATA_NOT_CHECKED`,
`NOTHING_TO_CHECK`.

Rows are only added: a database trigger refuses changes and deletes, and each row is sealed (HMAC) together with the row before it.
A row that is cut off at the very end cannot be noticed this way. Nothing is switched by any of this.

Errors: 404 for a day that is not in the log, 422 for bad input, 503 `LIVE_LOG_UNAVAILABLE` when the live log cannot be read.

The API gives advice only. It has no connection to any equipment.

New in the year tests: `weekMapePct` (forecast error of the 7-day average), `methods.betterRule` (the best simple rule we tried, chosen afterwards) and `highestHourMw` (the one highest hour of the year: before, with wind, with wind and plan). `unusualDays` compares the ways on the fifth of days for which the AI expected the biggest change, `carefulPlan` is the money of the careful plan, `cutPrice` says how both plans pay back without spare oil power if a cut costs people more (BDT 70 and 227, with and without spare oil power), `outsideCheck` compares our count of undelivered power with an outside study, and `dataCheck.caughtPct` says how many false readings are noticed. In a plan, `savings.planAdds` is what the plan adds after the wind has been counted.

Also in `/wind-backtest`: `zones` (nine zones: share of demand and of cuts, and the evening cuts avoided if no zone could help another), `guard` (how often the AI, yesterday and the 7-day average notice false data, with their false alarms) `timetableWorth` (value of one timetable a month beside the daily plan, and on how many days the mix sends a new plan) and `falseDays` (whole false days of several sizes: how many are noticed, and what the others would do). New ways in `methods` and `noSpareOilGwh`: `carefulTable` and `mix`. A plan for today has `openHours`: hours of yesterday that the operator had not published yet and the AI filled in, `filledHours` (hours of the last week that the operator left out; a straight line stands there) and `yesterday` (as measured). Every plan has `addedInCutHoursMw`: the most use added in an hour that had power cuts the day before. `guard.ways` has the plain formula too (`formula`, and `formulaStrict` with as many false alarms as the AI); `plainFormula` is its miss and its plan. `/backtest` has `stopDuringDay`: a trial of an automatic stop.

## Sealed forecasts

`docker compose exec api python -m app.cli seal-tomorrow` writes `app/data/sealed/<day>.json`. Errors: too early (before 5 pm in Bangladesh, or fewer than 14 hours of today known), already sealed, live log not readable. The worker runs the same step at 8:10, 9:40 and 11:10 pm. When a day is over, its measured hours are kept beside it in `<day>.measured.json`, because the live page forgets old days.

Test: `docker compose run --rm api pytest tests/test_sealed.py tests/test_demand.py tests/test_demand_proof.py`
