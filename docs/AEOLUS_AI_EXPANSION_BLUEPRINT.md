# AEOLUS AI Expansion Blueprint

**Purpose:** A practical, zero-additional-budget implementation plan for expanding AEOLUS (WindAI) for a hobby competition, using the existing application rather than rebuilding it.

**Intended implementation environment:** Google Antigravity IDE, with an AI coding agent working directly in the existing backend and frontend repositories.

**Important:** This is an implementation blueprint, not a set of Antigravity prompts. Work through it one feature at a time. Do not ask an agent to implement the entire document in one pass.

---

## 1. Project baseline and constraints

### 1.1 Current baseline

This blueprint is based on the AEOLUS handoff document and the user's update that the previously pending checks, fixes and merges have since been completed. Treat the following as the project baseline; do not reopen old tasks unless a new regression is found.

**Backend**

- FastAPI, Python 3.12, PostgreSQL 16, PostGIS and pgvector.
- SQLAlchemy 2 and Alembic migrations.
- Docker Compose and `uv` for local development.
- Groq API for the existing AI assistant.
- Gemini embeddings for the existing RAG implementation.
- Redis is configured. Celery exists in the project, but no Celery worker is deployed; do not design the new features around background jobs that cannot run.
- Render hosts the API. The free service sleeps after inactivity and has a cold-start delay.
- Neon hosts PostgreSQL.

**Existing backend capabilities**

- Authentication for one admin user, with access/refresh token handling.
- Site and turbine-class management, turbine power curves and layout generation.
- Ten seeded Bangladesh reference sites.
- Forty reference-site records in the model/data-preparation pipeline: thirty labelled US records and ten Bangladesh physics-only records.
- Site resource, physics yield, ML-corrected yield, site summary and ranking.
- A non-mutating what-if endpoint.
- Groq chat with site context and seven existing tools, plus streaming support.
- pgvector documentation retrieval using Gemini embeddings.
- English/Bangla summaries.
- Screening-level disclaimers on relevant results.

**Existing data and modelling limitations**

- `data/raw/training_table.csv` has forty site-level rows and twenty-six columns.
- Only the thirty US records are labelled with measured output. Bangladesh rows are physics-only and must not be treated as measured training labels.
- The `region` field is unreliable; use `state` when distinguishing US and Bangladesh records.
- The existing ML correction is a screening-level transfer from a small US sample. Bangladesh corrected values are scenarios, not bankable predictions.
- The current data handoff does **not** document turbine-level SCADA telemetry, blade-inspection photos, maintenance work orders, crew schedules, or actual operational fault labels.
- `app/physics/aep.py` contains the existing physics-yield implementation. Reuse it; do not create a competing AEP implementation without a verified reason.

**Frontend**

- Separate repository from the backend.
- Plain static HTML, CSS and JavaScript; no React/Vue framework.
- The dashboard HTML was split into `css/app.css`, `js/app.js`, `js/app-2.js`, `js/app-3.js` and `js/features/*.js`.
- `js/api.js` provides the existing API client, token handling, refresh handling, wake-up/error handling and base URL configuration.
- Vercel hosts the frontend. `/dashboard` is the existing dashboard route.

**Live services**

- Frontend: `https://aeolusai.vercel.app`
- Dashboard: `https://aeolusai.vercel.app/dashboard`
- API: `https://aeolus-api.onrender.com`

Check the actual repositories and deployed branch before editing. The handoff records historical branch names and states; the user's update supersedes the pending statuses in that handoff.

### 1.2 Hard constraints

1. Additional infrastructure/API budget: **$0**.
2. Reuse the current Render API, Neon database, Redis, Vercel frontend, Groq account and existing data.
3. Do not deploy a separate always-on Python ML service.
4. Do not rely on a Celery worker unless one is deliberately deployed and verified; the current baseline says none is deployed.
5. Do not train a large model from scratch.
6. Do not call Groq for deterministic calculations that ordinary Python code can perform.
7. Use the existing physics, ML, RAG and authentication services where possible.
8. Keep all engineering outputs labelled as screening/demo results, not bankable engineering advice.
9. Clearly label generated or simulated data. Never present it as a real measurement.
10. Avoid adding a new paid vendor for email, analytics, maps, inference or hosting.

### 1.3 Main product objective

Make AEOLUS visibly demonstrate four kinds of intelligence:

- **Predict:** estimate near-term wind conditions and expected generation.
- **Optimize:** propose a better turbine arrangement using explicit constraints and a numerical objective.
- **Detect:** identify unusual turbine telemetry patterns in a clearly labelled demonstration mode until real SCADA data is available.
- **Explain and guide:** use Groq to explain calculated results, coordinate existing backend tools and guide new visitors toward contacting the team.

The 3D/2D digital twin should remain the central visual interface. New capabilities should update or explain the map, selected site, turbines, charts and reports instead of becoming unrelated chatbot pages.

---

## 2. Scope and priority

### 2.1 Build first

| Priority | Capability | Why it belongs in the first release |
|---|---|---|
| P0 | Public landing page assistant and contact intake | Gives new visitors a useful entry point and a real way to reach the team. |
| P1 | Wind forecast and generation estimate | Uses free external weather data plus the existing turbine/yield logic. |
| P1 | Turbine layout optimizer | A strong visual demonstration that uses algorithms rather than paid AI inference. |
| P1 | What-if experience improvements | Builds on the existing non-mutating what-if endpoint rather than duplicating it. |
| P1 | AI operations workflow | Extends the existing Groq assistant and its tools; does not create multiple independent agents. |
| P2 | Turbine anomaly/health demonstration | Visually strong, but the current project data does not include real SCADA telemetry. |
| P2 | Unified engineering report | Extends existing report and bilingual summary functionality. |

### 2.2 Defer unless the first release is complete

- Blade-defect computer vision: no blade-image dataset or deployed inference service is documented.
- Real predictive maintenance: requires real SCADA telemetry and fault/maintenance labels.
- Maintenance scheduling: requires crew availability, work orders and service constraints.
- Financial/ROI advisor: requires defensible capital, operating, financing and tariff inputs.
- Multiple independent LLM agents or a new agent framework.
- A new hosted ML inference service.

These are not rejected permanently. They are excluded from the initial zero-cost scope because the known data and infrastructure do not support a credible implementation yet.

---

## 3. Target architecture

Keep the architecture simple:

```text
                         VERCEL — STATIC FRONTEND
                 ┌─────────────────────────────────┐
                 │  Public landing page  `/`        │
                 │  - Public contact assistant      │
                 │  - FAQ / contact form            │
                 ├─────────────────────────────────┤
                 │  Existing dashboard `/dashboard` │
                 │  - 2D/3D digital twin             │
                 │  - Forecast panel                 │
                 │  - Layout optimizer               │
                 │  - What-if comparison             │
                 │  - Turbine anomaly lab             │
                 │  - Existing AI assistant           │
                 │  - Engineering report              │
                 └────────────────┬────────────────┘
                                  │ HTTPS
                                  ▼
                       RENDER — EXISTING FASTAPI API
                 ┌─────────────────────────────────┐
                 │ Existing API client/auth/RAG     │
                 │ Existing site/yield/summary      │
                 │ Existing Groq model fallback     │
                 ├─────────────────────────────────┤
                 │ New forecast service             │
                 │ New layout optimization service  │
                 │ New anomaly demo service          │
                 │ Public assistant/contact routes   │
                 │ Existing assistant tool workflow  │
                 └────────────┬──────────────┬──────┘
                              │              │
                  ┌───────────▼───┐   ┌──────▼──────────┐
                  │ Neon Postgres │   │ Redis           │
                  │ sites, users, │   │ cache, rate     │
                  │ inquiries     │   │ limits          │
                  └───────────────┘   └─────────────────┘
                              │
                    ┌─────────▼──────────┐
                    │ Free external data │
                    │ e.g. Open-Meteo    │
                    └────────────────────┘

                  Groq: explanations, public FAQ chat,
                  and orchestration only — not physics.
```

### 3.1 Architecture rules

- Keep the existing backend as the only deployed API service.
- Keep the new services as ordinary modules called by FastAPI routes.
- Use Redis for short-lived caching/rate limiting where the existing project already supports it.
- Use PostgreSQL only for durable information that must survive restarts, such as contact enquiries and optional saved reports.
- Run bounded CPU calculations synchronously for the contest MVP. Do not introduce jobs that require an unavailable worker.
- Keep new modules separate from existing physics and assistant code, but call existing services instead of copying their logic.
- Do not expose internal/admin endpoints through the public assistant.
- Do not return secrets, raw stack traces, internal prompts, private RAG chunks or unrestricted database data to the frontend.

### 3.2 Repository inspection before each feature

The handoff verifies the top-level stack and some paths, but not every router/service/model filename. Before changing a feature:

1. Inspect the current branch, working tree and repository structure.
2. Find the existing route that handles the nearest related capability.
3. Find its service, schema, database model and tests.
4. Trace one real request from frontend to API and back.
5. Reuse the existing naming, response casing and error format.
6. Record any unknown or missing field instead of inventing it.

The route examples below are suggested API contracts, not proof that an identical router or path already exists. Adapt them to the actual codebase.

---

## 4. Feature A — Public landing page assistant and contact concierge

**Location:** the website root `/`, not `/dashboard`.

**Purpose:** Help new visitors understand AEOLUS, learn how to try the demo, ask basic questions, and contact the team. This is a public-facing concierge, not the engineering assistant used inside the dashboard.

### 4.1 Separate the two assistants

| Public landing assistant | Dashboard engineering assistant |
|---|---|
| Available without login | Uses the existing dashboard authentication/context rules |
| Explains AEOLUS and its public capabilities | Answers site-specific wind/resource/yield questions |
| Guides people to the dashboard and contact form | Uses existing site tools and RAG |
| Collects a contact enquiry after consent | Does not become a public contact intake endpoint |
| No site mutation, admin tools or private document access | Retains existing authorized functionality |

Do not simply place the existing dashboard chat widget on the landing page. The backend permissions, system context, tools and rate limits must remain separate.

### 4.2 Landing page experience

Add or update the root landing page while keeping `/dashboard` working exactly as before.

Recommended layout:

- Short AEOLUS description and clear explanation of what the platform does.
- Primary CTA: **Explore Dashboard** linking to `/dashboard`.
- Secondary CTA: **Talk to AEOLUS / Contact the Team**.
- Small feature overview: wind-resource screening, yield estimation, site ranking, layout tools and AI-assisted analysis.
- A floating assistant button on desktop and a reachable assistant panel on mobile.
- A visible fallback contact link/form even when the AI service is unavailable.

Before creating a new `index.html` or Vercel rewrite, inspect the frontend repository and Vercel routing configuration. Do not break the existing `/dashboard` deep link or static asset paths.

### 4.3 Public assistant capabilities

The assistant should be able to:

1. Explain what AEOLUS is and who it is for.
2. Explain that AEOLUS currently provides screening-level/demo analysis, not bankable engineering certification.
3. Explain the available dashboard modules in simple language.
4. Guide visitors to open the dashboard and select a site.
5. Answer a small curated set of FAQs about data sources, limitations, demo usage and the project team.
6. Identify contact intent: general question, collaboration, competition/project enquiry, feedback/bug report or other.
7. Offer the contact form when a person asks to reach the team.
8. Help the visitor write a concise message before submitting it.

It must not:

- Pretend to be a human team member.
- Promise a response time that the team has not committed to.
- Claim the team received a message before the API confirms successful storage.
- Give authoritative engineering, investment or safety advice.
- Query private admin data or call site mutation tools.
- Reveal environment variables, API keys, internal prompts or private documents.

### 4.4 Knowledge source

Create a small, curated **public-only** FAQ/knowledge source in the backend or frontend repository, in the location that matches the existing project structure.

It should contain only approved public facts:

- Project name and purpose.
- Public feature descriptions.
- How to use the dashboard.
- Known data/model limitations.
- Public contact details and links, if the team has confirmed them.
- A clear explanation of screening-level output.

Do not blindly reuse all existing `rag_docs` or pgvector chunks. The existing RAG corpus may contain internal/team documentation. Only explicitly approved public material may be passed to the public assistant.

For the first version, use a short curated FAQ injected into the Groq request or a lightweight keyword retrieval method. Do not spend Gemini embedding calls to build another vector index for a small FAQ.

### 4.5 Backend API design

Suggested public routes, adjusted to match the existing route conventions:

**Public assistant chat**

`POST /api/v1/public/assistant/chat`

Request fields:

- `message`: required, trimmed, bounded length.
- `session_id`: optional random client-generated identifier; do not use it as an authentication credential.
- `language`: optional; otherwise infer from the visitor's message.

Response fields:

- `reply`: user-facing assistant message.
- `suggested_actions`: small list of safe actions such as `open_dashboard` or `contact_team`.
- `contact_offer`: boolean or structured indication that the contact form should be offered.
- `service_status`: optional status to support graceful fallback.

The first release can use ordinary JSON request/response rather than streaming. Reuse the existing Groq provider/model fallback layer, but do not route public messages through the dashboard `/chat` handler or grant the public assistant the dashboard's seven tools.

**Contact submission**

`POST /api/v1/public/contact`

Suggested fields:

- `name`: required.
- `email`: required and validated.
- `organization`: optional.
- `topic`: required enum or constrained string.
- `message`: required and length-bounded.
- `consent`: required boolean confirming permission to use the submitted details to respond.
- `website`: hidden honeypot field; if populated, reject or silently discard according to the chosen spam strategy.

The public chat should not ask for contact details until the visitor chooses to contact the team. Keep contact details out of ordinary assistant context wherever possible.

**Admin enquiry inbox**

Suggested protected routes:

- `GET /api/v1/admin/contact-inquiries`
- `GET /api/v1/admin/contact-inquiries/{inquiry_id}`
- `PATCH /api/v1/admin/contact-inquiries/{inquiry_id}` to update status or internal note, if needed.

Use the existing admin Bearer authentication. Never expose this inbox through a public route.

### 4.6 Data persistence and notifications

- Add a SQLAlchemy model and Alembic migration for contact enquiries.
- Store the minimum useful fields, submission timestamp, status and consent record.
- Suggested statuses: `new`, `reviewed`, `replied`, `closed`.
- Do not store the entire public chat transcript by default. Store the final submitted enquiry, not every message.
- Build a simple protected inbox view in the existing admin/dashboard interface, or at minimum a protected API with an agreed way for the admin to review enquiries.
- Email notifications are optional only if an email/SMTP integration already exists and can be used without a new paid service. No email provider or SMTP configuration is confirmed in the handoff; do not invent one.

### 4.7 Abuse protection and fallback

- Reuse the existing Redis-backed rate-limiting approach if it is present and suitable.
- Set a stricter public limit than the authenticated dashboard assistant. A sensible starting policy is a small per-IP message limit, a per-session turn cap and a maximum message size; tune it after inspecting the current limiter.
- Validate and normalize all inputs on the backend, not only in JavaScript.
- Add a honeypot to the contact form and enforce a submission limit.
- Keep each public assistant turn to one Groq completion where practical. No unbounded tool loop.
- When Groq is unavailable or rate-limited, show the curated FAQ/fallback links and the ordinary contact form.
- When Render is sleeping, use the existing API wake-up handling and clearly show that the service is starting. Do not show a fake successful submission.
- The UI must say **Message submitted** only after the contact API confirms success.

### 4.8 Acceptance criteria

- `/` loads as the public landing page.
- `/dashboard` still loads directly and refreshes correctly.
- The public assistant works without login.
- The public assistant answers only from approved public project information and safe general guidance.
- It cannot call dashboard tools or access private RAG material.
- A visitor can submit a contact enquiry successfully.
- Invalid, oversized and repeated submissions are rejected safely.
- An authenticated admin can review submitted enquiries.
- The public form remains usable if Groq is unavailable.
- No new paid service or separate deployment is introduced.

---

## 5. Feature B — Wind forecast and expected generation

**Purpose:** Show a near-term wind forecast for a selected Bangladesh reference site and convert forecast wind conditions into an indicative turbine/farm generation curve.

### 5.1 Data source

Use a free weather forecast API such as Open-Meteo, subject to its current terms and request limits. It is an external data source, not a trained AEOLUS forecast model.

Before implementation, confirm:

- The actual site coordinate fields and units in the database/API.
- The selected turbine's hub height and available power curve.
- Whether the provider returns a wind-speed height that matches the turbine input.
- The current API response format and attribution requirements.

Do not silently convert wind speed from one height to another. If a height adjustment is needed, document the assumptions and expose them in the response/report.

### 5.2 Calculation flow

1. Receive the selected `site_id` and an allowed forecast horizon, initially 24–72 hours.
2. Load the site's stored coordinates and the selected turbine class/power curve.
3. Fetch hourly wind speed and direction from the external provider.
4. Cache the response in Redis by location, requested variables and forecast time window.
5. For each time bucket, use the existing turbine power-curve implementation to estimate output.
6. Aggregate turbine output into farm output only when the turbine count/layout is known.
7. Calculate expected energy for each interval and the total over the forecast horizon.
8. Return the source, timestamps, model assumptions and screening disclaimer.
9. Optionally ask Groq to explain the structured result in plain language. Groq must not calculate the energy numbers.

### 5.3 Suggested response structure

- `site_id`
- `forecast_source`
- `generated_at`
- `forecast_hours`
- `wind_height_m`
- `assumptions`
- `series[]`: timestamp, wind speed, wind direction, estimated power, estimated energy for the interval
- `total_estimated_energy_kwh`
- `estimated_capacity_factor`, only when the required rated capacity and time window are known
- `disclaimer`

Use the project's existing snake_case response convention for this API family unless the actual router establishes otherwise.

### 5.4 Frontend presentation

Add a **Wind Forecast** panel to the selected-site view:

- 24/48/72-hour horizon control.
- Wind speed and direction chart.
- Estimated generation chart.
- Total expected energy for the selected horizon.
- Data source and last-updated timestamp.
- Assumptions/limitations popover.
- Loading, stale-cache, no-data and API-error states.

The chart should be linked to the selected site. Selecting another site must reload or switch to the correct forecast cache key.

### 5.5 Acceptance criteria

- The user can request a forecast for a selected site.
- Forecast data is cached and repeated visits do not unnecessarily call the provider.
- A valid power curve is used for estimated output.
- Missing coordinates or power-curve data produce an actionable error, not fabricated values.
- The UI distinguishes external weather forecast from AEOLUS-derived generation estimates.
- All values are labelled as estimates/screening results.
- The dashboard remains usable when the weather provider is unavailable.

---

## 6. Feature C — AI turbine layout optimizer

**Purpose:** Turn the existing layout-generation capability into a constrained optimization feature and visualize the result on the existing 2D/3D digital twin.

### 6.1 Reuse before adding

The backend already has turbine classes, power curves, site/turbine management and layout generation. Find and reuse these implementations.

Do not assume a wake model exists. The documented existing `app/physics/aep.py` calculates yield; the handoff does not establish that it models turbine-to-turbine wake interactions. Do not label the existing site-level ML correction as a wake model.

### 6.2 Required inputs

Use only inputs that exist in the current schema or are explicitly added and validated:

- Site and its actual geometry/valid placement boundary.
- Turbine class.
- Turbine count.
- Minimum turbine spacing.
- Wind direction/resource assumptions.
- Any supported layout constraints.

If the site model has only a centre point and no polygon/area boundary, do not pretend to enforce a real site boundary. Either add a clearly defined permitted area or restrict this feature to a layout preview with transparent limitations.

### 6.3 Optimization approach

Start with a deterministic, bounded algorithm that runs on the existing Render API without another service.

Recommended progression:

1. Generate a baseline layout using the existing layout generator.
2. Generate a bounded set of candidate layouts within validated constraints.
3. Score each candidate using the available physics.
4. Reject candidates that violate hard constraints such as minimum spacing or the permitted boundary.
5. Return the best candidate, the baseline and the score comparison.

A genetic algorithm or differential evolution can be introduced only if the simpler candidate-search approach proves insufficient. Keep a fixed maximum candidate count and runtime budget so a public request cannot exhaust the free instance.

### 6.4 Wake model decision gate

Before promising wake-loss reduction, verify whether the existing code has a validated wake model and the necessary turbine inputs, such as rotor diameter and thrust coefficient.

- **If suitable inputs/model exist:** reuse the implementation and document its assumptions.
- **If not:** implement a clearly identified simplified wake approximation only if the team can document its parameters, or initially optimize geometric spacing without claiming precise AEP improvement.
- Do not invent turbine specifications or claim CFD-grade accuracy.

The optimizer's numeric result must come from deterministic backend calculations, not from Groq.

### 6.5 Suggested API contract

Add an optimization route beside the existing layout-generation route, following its actual router and naming conventions. A likely shape is a `POST` under the selected site's layout resource.

Request may include:

- turbine class identifier
- turbine count
- minimum spacing
- optimization objective/settings supported by the model

Response should include:

- baseline layout
- optimized layout
- objective/score for each
- constraint checks and any violations
- model name/version and assumptions
- candidate count and runtime
- estimated energy/wake comparison only if the physics supports it
- disclaimer

### 6.6 Frontend presentation

Add an **Optimize Layout** action beside the existing layout controls.

Show:

- Baseline layout and optimized layout on the same digital twin.
- A clear toggle between the two configurations.
- Turbine positions and spacing indicators.
- Before/after score cards.
- Constraint validation.
- A short explanation generated from the returned numeric facts.
- A warning when the wake model or site geometry is simplified.

Do not silently overwrite the user's saved layout. Optimization should be a preview. Saving/applying the result must be a separate explicit action and use the existing authorized write path.

### 6.7 Acceptance criteria

- The optimizer reuses the existing layout and turbine services.
- It respects validated geometry and spacing constraints.
- It is deterministic for the same input/seed, or returns the seed used.
- It has a bounded candidate count and runtime.
- It never mutates the saved layout merely by previewing.
- It does not claim unsupported wake/AEP accuracy.
- The dashboard makes the original and optimized layouts visually comparable.

---

## 7. Feature D — Turbine health and anomaly demonstration

**Purpose:** Demonstrate anomaly detection visually while being honest that the current dataset does not contain real SCADA telemetry.

### 7.1 Important data limitation

The documented forty-row training table contains site-level capacity/output information. It is not a turbine sensor dataset. There are no documented real temperature, vibration, gearbox, generator, pitch, power-quality or fault-label time series.

Therefore, the first version must be named something like **Turbine Health Lab (Simulated Telemetry)** or **Anomaly Detection Demo**. Do not present it as real predictive maintenance on operating turbines.

A later real-data version can accept a suitable SCADA dataset or a permitted public turbine telemetry dataset. That is a separate milestone.

### 7.2 First implementation

- Create reproducible simulated turbine telemetry with normal operating patterns and a small number of injected anomalies.
- Label every generated record and chart **SIMULATED DEMO DATA**.
- Use an explainable anomaly detector. Prefer an existing installed ML dependency if it is already present and tested. If not, begin with a robust statistical detector such as median/MAD or rolling-baseline deviations instead of adding a heavy stack.
- Use a fixed random seed for repeatable demonstrations.
- Return the measurements/features that caused each anomaly flag.
- Do not convert a demo anomaly score into a real-world remaining-useful-life estimate or a guaranteed failure probability.

### 7.3 Frontend presentation

Add a **Turbine Health Lab** view with:

- Turbine selector.
- Simulated sensor timeline.
- Normal/anomaly markers.
- Anomaly score and severity band, clearly marked as demo output.
- Explanation of which simulated signals caused the flag.
- A reset/regenerate demo action.
- A visible simulated-data label that cannot be hidden in the UI.

Groq can convert structured anomaly findings into a short explanation and recommended inspection checklist. The detector itself must calculate the anomaly score.

### 7.4 Acceptance criteria

- Every generated data point is identifiable as simulated.
- The detector is deterministic for repeatable contest demonstrations.
- The UI explains which inputs triggered an anomaly.
- Groq cannot invent sensor readings or override the detector's result.
- No real predictive-maintenance or failure-probability claim is made.

---

## 8. Feature E — Improve the existing what-if simulator

**Purpose:** Make the current non-mutating what-if endpoint easier to use and more visual. This is an enhancement, not a replacement backend feature.

### 8.1 Reuse the existing endpoint

The backend already has a `POST /what-if` capability documented as non-mutating. Inspect its actual request/response schema and the current frontend caller before adding fields or another route.

### 8.2 Scenario presets

Add useful presets only for parameters the existing backend supports, for example:

- Change assumed wind speed.
- Change wind direction.
- Change turbine count.
- Change turbine class.
- Change spacing/layout, if supported.

Do not display a control for a parameter that the backend does not actually calculate.

### 8.3 Comparison UI

Show baseline versus scenario:

- Estimated AEP.
- Capacity factor.
- Installed capacity, if available.
- Other supported metrics returned by the API.
- Delta and percentage change only when the baseline is non-zero and units match.

After the backend returns numeric results, Groq may explain the differences. It must not generate the numeric comparison.

### 8.4 Acceptance criteria

- The simulator uses the existing non-mutating API.
- Running a scenario does not alter saved site/turbine/layout data.
- The UI only exposes supported inputs and metrics.
- Comparison units and labels are correct.
- AI explanations quote the backend result, not invented numbers.

---

## 9. Feature F — One operations assistant, not five separate agents

**Purpose:** Make the existing site-aware Groq assistant demonstrate multi-step analysis without adding multiple model deployments or a multi-agent framework.

### 9.1 Reuse the existing assistant

The handoff records an existing Groq assistant with seven tools and up to four tool rounds. Inspect the merged implementation and preserve its working model fallback, streaming, rate limits, citations and language handling.

Do not rebuild the existing chat endpoint and do not deploy separate agents.

### 9.2 Orchestration workflow

Expose a small set of user-facing workflows that coordinate existing backend capabilities. Examples:

- **Analyze this site:** collect resource, physics yield, ML yield, ranking/summary and available forecast results.
- **Compare this scenario:** call the existing what-if operation and explain the delta.
- **Explain this layout:** inspect the current or optimized layout and summarize validated constraints/results.
- **Prepare an operations summary:** combine available anomaly demo findings, forecast and yield results.

A workflow should call deterministic services first, assemble a structured result and then request one concise Groq explanation. Avoid unnecessary agent loops.

### 9.3 Visible execution trace

Show a small, truthful execution panel in the dashboard:

- Tool/service name.
- Status: pending, completed or failed.
- Short result summary.
- Source/citation where available.

Show tool execution, not hidden chain-of-thought or invented reasoning. Each status must correspond to a real backend call.

### 9.4 Suggested response shape

Where practical, keep assistant responses structured:

- `answer`: final user-facing explanation.
- `actions[]`: actual tool/service calls made, with status and safe summary.
- `sources[]`: existing citations/source references.
- `data_points[]`: numeric facts with units and source labels.
- `disclaimer`: screening/demo limitations.

Do not break the current stream contract unless there is a clear migration plan for the frontend.

### 9.5 Acceptance criteria

- Existing chat questions continue to work.
- Existing tool calls and RAG citations are preserved.
- A workflow's trace reflects real backend calls.
- The assistant cannot invent data that the services did not return.
- Tool rounds, output tokens and rate limits remain bounded.
- The existing Groq model fallback remains the only LLM provider path for this workflow.

---

## 10. Feature G — Unified AI engineering report

**Purpose:** Extend the current report and English/Bangla AI summary so the new analysis modules appear in one coherent engineering-style report.

### 10.1 Reuse existing report path

The project already has report functionality and bilingual summaries. Extend the current report generator instead of creating a parallel PDF/report system.

### 10.2 Report sections

Include sections only when the relevant data is available:

1. Site overview and coordinates.
2. Wind-resource assessment.
3. Physics yield and existing ML-corrected yield, with the existing caveats.
4. Forecast window, source, timestamps and expected generation, if fetched.
5. Baseline and optimized layout comparison, if optimization was run.
6. What-if scenario comparison, if requested.
7. Turbine anomaly findings, with a prominent **simulated telemetry** label when applicable.
8. AI-generated executive summary and recommendations.
9. Data sources, model assumptions and limitations.

### 10.3 Calculation and language rules

- All tables and numeric values must come from backend service results.
- Groq may write the narrative, but it must not calculate or alter numbers.
- Preserve English/Bangla support if it is already available in the existing summary path.
- Omit unsupported statistics. Do not display an empty or invented P50/P75/P90 value; show a clear unavailable label only if it is useful.
- Include the screening-level disclaimer in the report.

### 10.4 Acceptance criteria

- Existing report output still works.
- New sections are conditional on actual result availability.
- Numeric values match the API responses.
- Simulated data is labelled in every relevant report section.
- The report records sources, assumptions and limitations.

---

## 11. Public and dashboard assistant security boundaries

This section applies to the public landing assistant and the existing dashboard assistant.

- Public routes are anonymous but strictly rate-limited and input-validated.
- Dashboard routes retain existing authentication and authorization.
- Admin enquiry routes require the existing admin Bearer token.
- The public assistant has no access to the dashboard's site tools, CRUD operations, admin functions or private RAG content.
- Never put Groq, Gemini, database, JWT or Redis credentials in frontend JavaScript or Vercel public variables.
- Do not log full contact messages, email addresses or tokens in ordinary application logs.
- Avoid storing unnecessary public chat history.
- Sanitize text rendered into HTML; use `textContent` or the existing safe rendering approach rather than injecting untrusted user content as HTML.
- Keep CORS restricted to the real production origin and explicitly approved local development origin. Do not use wildcard CORS as a shortcut.
- Use generic public error responses; log server-side details without exposing stack traces.
- Apply per-IP/session quotas to the public bot so anonymous traffic cannot consume the Groq allowance.

---

## 12. Free-tier and reliability rules

### 12.1 Keep the current deployment shape

- Vercel: static frontend.
- Render: one existing FastAPI service.
- Neon: existing PostgreSQL database.
- Redis: existing cache/rate-limit service.
- Groq: existing LLM account.
- Gemini: existing embeddings only where the current RAG system needs them.

### 12.2 Do not add infrastructure casually

Do not add a new Render service, GPU endpoint, queue worker, paid email service, vector database or analytics platform for these features.

### 12.3 Cold starts and API failure

- Reuse the existing frontend API wake-up banner and error handling.
- Use short, bounded external HTTP timeouts.
- Cache weather responses so an API outage does not remove the entire forecast panel.
- Display stale-cache timestamps; do not label stale data as live.
- If the API is down, keep the landing page and static contact fallback visible.
- Do not create endless retry loops in the frontend.

### 12.4 Groq usage

Use Groq for:

- Public FAQ/contact guidance.
- Explaining forecasts and optimization results.
- Summarizing existing tool results.
- Writing report narrative.

Do not use Groq for:

- Power-curve calculations.
- AEP calculations.
- Layout optimization scoring.
- Anomaly-score calculations.
- Unit conversions or deterministic comparisons.

Keep completions bounded, avoid repeated calls for the same result and respect the existing model fallback/rate-limit implementation.

---

## 13. Suggested implementation sequence

Implement each phase as a separate, reviewable unit. Do not start the next phase until the current phase passes its acceptance checks.

### Phase 0 — Establish a safe working baseline

- Confirm the intended backend and frontend branches contain the merged work.
- Confirm both repositories have a clean working tree before creating a feature branch.
- Run the existing backend test suite and frontend JavaScript syntax checks once before changes.
- Record baseline test results.
- Confirm the live dashboard still loads and the existing main demo path works.
- Do not repeat or rewrite completed historical work just because it appears as pending in an older handoff note.

**Exit condition:** the team knows the exact branches, baseline test result and current deployed version.

### Phase 1 — Public landing page and contact concierge

1. Inspect root routing, the existing static entry point and Vercel rewrites.
2. Add the public landing page without changing `/dashboard` behaviour.
3. Add the public FAQ knowledge source.
4. Add the anonymous assistant endpoint with no dashboard tools.
5. Add contact persistence and migration.
6. Add authenticated admin enquiry retrieval.
7. Add the landing-page chat widget and contact form.
8. Add spam protection, rate limits and failure states.
9. Test root route, dashboard direct route, refresh and contact submission.

**Exit condition:** a new visitor can understand the project and submit a message that an authenticated admin can review.

### Phase 2 — Wind forecast

1. Verify site coordinates and turbine power-curve schema.
2. Verify weather provider variables, height and usage terms.
3. Implement provider client with timeout and Redis cache.
4. Implement generation calculations by reusing the existing power curve.
5. Add the forecast API route and tests.
6. Add the forecast panel and chart.
7. Test several seeded sites, provider failure and cached responses.

**Exit condition:** the selected site's forecast and derived generation are visible, sourced and clearly labelled as estimates.

### Phase 3 — Layout optimizer

1. Inspect current layout generation and site geometry.
2. Confirm whether a wake model and required turbine parameters exist.
3. Define the supported objective and hard constraints.
4. Implement bounded candidate search and scoring.
5. Add optimizer API tests, including infeasible layouts and runtime bounds.
6. Add baseline/optimized comparison to the digital twin.
7. Ensure preview does not mutate the saved layout.

**Exit condition:** a judge can run optimization and compare the two layouts, with assumptions clearly visible.

### Phase 4 — Scenario and operations workflow

1. Improve the existing what-if interface without duplicating its endpoint.
2. Add a bounded composite analysis workflow to the existing assistant.
3. Show real tool execution statuses and structured results.
4. Preserve streaming, citations, model fallback and rate limits.
5. Test tool failures and partial results.

**Exit condition:** the user can request a site/scenario analysis and see which actual services were used.

### Phase 5 — Anomaly demonstration and unified report

1. Confirm that no suitable real SCADA data has been added since the handoff.
2. If none exists, implement the clearly labelled simulated telemetry mode.
3. Add deterministic anomaly detection and explanation.
4. Extend the existing report generator with available forecast/layout/scenario/anomaly results.
5. Verify simulated-data labels and report disclaimers.

**Exit condition:** the anomaly demo is repeatable and honest about its data; the report integrates available module results.

### Phase 6 — Competition hardening

- Freeze feature work before the final demonstration.
- Test the public landing page and dashboard on a fresh browser session.
- Test a Render cold start and the visible wake-up state.
- Test Groq throttling/fallback behaviour without repeatedly spamming the live API.
- Test the weather provider failure/cache path.
- Verify that contact enquiries persist and appear in the admin inbox.
- Rehearse one complete path from landing page to site analysis, optimization, scenario comparison and report generation.
- Record a short backup demonstration video/screen recording.
- Do not add last-minute features after the freeze unless they fix a release-blocking defect.

---

## 14. Testing and completion checklist

### Backend

- Existing tests remain green.
- New route tests cover valid, invalid, missing and unauthorized requests.
- New Alembic migration upgrades a clean test database.
- Public contact endpoint rejects invalid email, empty consent, oversized message and honeypot submissions.
- Public endpoint rate limits work with Redis and fail safely if Redis is unavailable.
- Public assistant cannot invoke dashboard/admin tools.
- Forecast tests use a mocked provider; ordinary tests must not depend on a live external API.
- Forecast calculations use the existing power curve and correct units.
- Optimizer tests cover spacing, boundary, deterministic behaviour and runtime bounds.
- Optimizer preview does not mutate stored layout.
- Anomaly tests prove that the same seed produces the same data/results.
- What-if remains non-mutating.
- Groq tests mock provider responses and model fallback; do not spend live tokens in the normal automated test suite.
- Report values match the underlying service responses.

### Frontend

- `node --check` passes for every JavaScript file, including new modules.
- Root landing page and `/dashboard` both load directly.
- Refreshing `/dashboard` does not produce a Vercel 404.
- Public assistant has loading, success, empty, rate-limit, API-sleep and error states.
- Contact success appears only after server confirmation.
- Dashboard panels handle no data, stale data and API errors.
- Charts label units and data source.
- Layout preview clearly distinguishes baseline from optimized.
- Simulated anomaly data has a persistent visible label.
- Mobile layout and keyboard accessibility are checked.

### Deployment

- No secrets are added to frontend files or public variables.
- CORS only includes approved origins.
- Render environment variables are documented; no new paid secret/provider is required.
- Database migration has been applied successfully before code relies on the new table.
- Vercel production branch is the intended merged branch.
- Existing `/dashboard` URL remains the same.
- Live health, login, current site list, yield, chat and new feature smoke tests pass.

---

## 15. Antigravity implementation discipline

This project is being developed through an AI coding IDE. The blueprint should be treated as the source of truth, but the coding agent must inspect the actual code before making assumptions.

For every feature-sized task:

1. Read this blueprint and the relevant existing project documentation first.
2. Inspect the actual files, routes, schemas and tests involved.
3. State the intended files and implementation approach before broad edits.
4. Implement only the current feature or subtask.
5. Run the smallest relevant tests, then the full existing test suite when appropriate.
6. Report every file changed and every fix made while testing. No silent fixes.
7. Clearly list assumptions, unavailable data and any incomplete work.
8. Do not commit, push, merge or deploy unless the user explicitly asks.
9. Do not refactor unrelated files or silently alter existing behaviour.
10. If a required field, API response or model capability is missing, stop that specific implementation path and report the gap instead of inventing it.

The agent's completion report for each task should contain:

- What was implemented.
- Files created/modified.
- API/UI behaviour changed.
- Tests run and their results.
- Any fixes made during testing.
- Assumptions and known limitations.
- Manual verification still required.
- The next smallest task from this blueprint.

Keep the work incremental. A successful small, tested feature is preferable to a large unreviewed rewrite.

---

## 16. Final recommended competition scope

If time becomes tight, protect this order:

1. **Public landing page + contact assistant** — a complete public entry point and a real contact workflow.
2. **Wind forecast + estimated generation** — a new useful data-driven capability.
3. **Layout optimizer** — the strongest interactive engineering demonstration.
4. **What-if + operations assistant integration** — makes existing AI and simulation capabilities feel connected.
5. **Unified report** — turns the results into a coherent deliverable.
6. **Simulated turbine anomaly lab** — add only after the core path is stable.

The strongest demo is not a collection of unrelated AI buttons. It is one connected workflow:

**A visitor learns about AEOLUS on the landing page → opens the dashboard → selects a Bangladesh site → reviews wind and generation forecasts → optimizes turbine placement → tests a what-if scenario → asks the existing assistant to explain the results → generates an engineering report.**

The public landing assistant supports discovery and contact. The dashboard assistant supports engineering analysis. The numerical engine calculates; Groq explains and coordinates. The digital twin visualizes the results.

That is the intended AEOLUS direction: a free-tier, AI-assisted wind-energy screening and decision-support demonstrator, with clear boundaries around simulated data and engineering accuracy.
