# Assistant stream

`POST /api/v1/chat/stream` · Bearer token · limited by `CHAT_RATE_LIMIT` per IP · needs `GROQ_API_KEY`.

Request: `{"messages": [{"role": "user", "content": "..."}], "site_id": "<optional uuid>", "dashboard": {...}}`

Response: `text/event-stream`. Each frame is `data: <json>`; the last one is `data: [DONE]`.

| `type` | Fields | Meaning |
|---|---|---|
| `agent` | `event: "routing"` | The main agent is choosing |
| `agent` | `event: "plan"`, `agents: [{id, label}]`, `routed_by: "ai" \| "rules"` | Chosen specialists |
| `agent` | `event: "step_start"`, `id`, `agent`, `label` | A tool or documentation search started |
| `agent` | `event: "step_end"`, `id`, `ok` | It ended |
| `agent` | `event: "waiting"`, `seconds` | All models are rate limited; the stream continues by itself |
| `thinking` | `text` | Model reasoning (not shown in the app) |
| `token` | `text` | A piece of the answer |
| `site_action`, `ui_action` | `action` | For the app: a created site, a delete proposal, a dashboard change |
| `error` | `text` | The answer failed |

HTTP errors (before the stream opens): 401, 404 `SITE_NOT_FOUND`, 422, 429, 503 `CHAT_UNAVAILABLE` (no key). Model failures arrive as `error` frames with HTTP 200.

## Manual test
1. "Create the best site for 60 MW and tell me if it is profitable": Design agent + Finance agent, a `site_action`, then the answer.
2. "How accurate is AEOLUS?": Knowledge agent, answer citing the documentation.
3. "Write a haiku about the sea": General agent, no steps.

Tests: `docker compose run --rm api pytest tests/test_chat_agents.py tests/test_chat_api.py tests/test_chat_tools.py`

Code: `app/services/chat_agents.py` (agents, routing), `app/services/chat_service.py` (stream), `frontend/js/features/agent-trace.js` (display).
