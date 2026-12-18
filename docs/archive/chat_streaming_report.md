# Chat SSE Token Streaming — Implementation Report

Added real Server-Sent Events (SSE) token streaming on `POST /api/v1/chat/stream` while keeping the existing `POST /api/v1/chat` endpoint intact.

---

## 1. Codebase Exploration Summary

- **Framework & routing:** FastAPI application built in [`app/main.py`](../app/main.py#L43-L95) (`create_app()`), mounting domain routers under `API_PREFIX = "/api/v1"` (`chat.router` at `/api/v1/chat`).
- **Existing endpoint:** [`app/api/routers/chat.py`](../app/api/routers/chat.py#L90-L130) (`POST /api/v1/chat`) already streamed plain text (`text/plain; charset=utf-8`) using the synchronous `groq.Groq` client with `stream=True`, without SSE framing, reasoning tokens, or `Cache-Control` / `X-Accel-Buffering` headers.
- **Request & message building:** `ChatIn` accepts `{"messages": [{"role": "user" | "assistant", "content": "..."}]}` (`1–50` messages, `1–8000` chars each). The handler prepends `SYSTEM_PROMPT` as `{"role": "system", "content": ...}` followed by the client's `messages`.
- **Auth & rate limiting:** Protected by `CurrentUser` Bearer JWT verification ([`app/api/deps.py`](../app/api/deps.py#L26-L35)) and `@limiter.limit(chat_limit)` (`CHAT_RATE_LIMIT = "20/minute"` per IP in [`app/core/rate_limit.py`](../app/core/rate_limit.py#L28-L30)).
- **Database persistence:** None. No chat tables exist; the client sends the full conversation history on each request.
- **SDK & model behavior (`groq==1.7.0`):** `AsyncGroq.chat.completions.create` supports `reasoning_effort` and `include_reasoning`, and `ChoiceDelta` exposes `.reasoning` and `.content`. Those parameters are supported on `openai/gpt-oss-120b`, whereas non-reasoning fallback models (`llama-3.3-70b-versatile`, `llama-3.1-8b-instant`) reject them with HTTP `400`.

---

## 2. Requirement Compliance

| # | Requirement | Status | Details |
|---|---|---|---|
| **1** | Keep existing endpoint working | Done | `chat()` (`POST /api/v1/chat`) in [`app/api/routers/chat.py`](../app/api/routers/chat.py#L90-L130) is unchanged in behavior; all 8 original tests in [`tests/test_chat_api.py`](../tests/test_chat_api.py#L53-L103) continue to pass. |
| **2** | Add `POST /chat/stream` matching prefix, schema & auth | Done | Added `@router.post("/stream", ...)` → `POST /api/v1/chat/stream` ([`chat.py`](../app/api/routers/chat.py#L175-L243)) with `ChatIn`, `CurrentUser`, and `@limiter.limit(chat_limit)`. |
| **3** | Use `AsyncGroq` with `stream=True`, non-blocking | Done | Added `@lru_cache def _async_client() -> groq.AsyncGroq` ([`chat.py`](../app/api/routers/chat.py#L78-L80)) and `async def chat_stream(...)` using `await client.chat.completions.create(..., stream=True)` and `async for chunk in stream`. |
| **4** | Reuse system prompt, history & logic without duplication | Done | Extracted `_require_groq_key()` and `_build_messages(body)` ([`chat.py`](../app/api/routers/chat.py#L65-L87)) shared by both endpoints, preserving `SYSTEM_PROMPT`, `MODELS`, `RETRY_STATUS`, and `ChatUnavailableError`. |
| **5** | Return `StreamingResponse` with SSE media type & headers | Done | Returns `StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)` with `Cache-Control: no-cache` and `X-Accel-Buffering: no` ([`chat.py`](../app/api/routers/chat.py#L38-L41), [L241](../app/api/routers/chat.py#L241)). |
| **6** | SSE JSON format & `[DONE]` terminator | Done | `_sse_event()` and `_chunk_events()` ([`chat.py`](../app/api/routers/chat.py#L140-L156)) format each event as `data: <json>\n\n` via `json.dumps` for `thinking` (`delta.reasoning`), `token` (`delta.content`), and `error`, ending with `data: [DONE]\n\n` ([`chat.py`](../app/api/routers/chat.py#L238-L239)). |
| **7** | `reasoning_effort="low"`, `include_reasoning=True`, SDK check | Done | Passed for `openai/gpt-oss-120b` via `REASONING_MODELS` ([`chat.py`](../app/api/routers/chat.py#L33), [L201-L203](../app/api/routers/chat.py#L201-L203)), and omitted when falling back to non-reasoning Llama models so fallback does not fail with HTTP `400`. |
| **8** | DB save, disconnect handling, `try/except` error events | Done | No DB persistence exists for chat. `gen()` catches `asyncio.CancelledError` on client disconnect without emitting `[DONE]`, catches `Exception` to emit `{"type": "error", "text": ...}` (also handles `chunk.x_groq.error`), and closes the upstream Groq stream in `finally` via `_close_stream()` ([`chat.py`](../app/api/routers/chat.py#L159-L240)). |
| **9** | CORS allows frontend origin | Verified (no edit needed) | `CORSMiddleware` in [`app/main.py`](../app/main.py#L58-L65) already covers all configured `CORS_ORIGINS` (`POST`, `Authorization`, `Content-Type`). Verified in `test_stream_cors_allows_configured_origin` ([`test_chat_api.py`](../tests/test_chat_api.py#L279-L284)). Current active `CORS_ORIGINS` is `['http://localhost:5501', 'http://127.0.0.1:5501']`. |
| **10** | Exclude route from gzip/compression middleware | Verified (no edit needed) | Confirmed no `GZipMiddleware` or compression middleware exists in `app/`. |
| **11** | Read `GROQ_API_KEY` from existing config/env | Done | `_require_groq_key()` reads `get_settings().groq_api_key` ([`app/core/config.py`](../app/core/config.py#L38)); no secrets hardcoded. |

---

## 3. Verification Results

All checks below ran after the final edit:

- **Lint & formatting:**
  - `docker compose run --rm --no-deps api ruff check app tests` → `All checks passed!`
  - `docker compose run --rm --no-deps api ruff format --check app/api/routers/chat.py tests/test_chat_api.py` → `2 files already formatted`
- **Chat test suite (`tests/test_chat_api.py`):**
  - `docker compose run --rm --no-deps api pytest tests/test_chat_api.py -v` → **`20 passed`** (`6.38s`)
  - Includes auth (`401`), missing key (`503`), invalid role (`422`), SSE headers & `json.dumps` escaping, `reasoning_effort="low"` / `include_reasoning=True` verification + fallback omission, `502`/`503` pre-stream handling, mid-stream error & `x_groq.error` SSE events, CORS header check, and an ASGI `asyncio.Event`-gated incremental streaming test (`test_stream_delivers_chunks_incrementally`).
- **Full pytest suite:**
  - `docker compose run --rm --no-deps api pytest` → **`250 passed, 1 failed`**
  - `tests/test_health.py::test_health_live_dependencies` failed only because `--no-deps` ran without `aeolus-redis` (host port `6379` is already occupied by an unrelated container `ims-redis`).
- **Live HTTP/uvicorn + Groq `openai/gpt-oss-120b` check:**
  - Tested against a live `uvicorn` process (`aeolus_test` DB, Bearer token from `POST /api/v1/auth/login`) sending `{"messages":[{"role":"user","content":"hi"}]}`:
    - HTTP `200`, `content-type: text/event-stream; charset=utf-8`, `cache-control: no-cache`, `x-accel-buffering: no`.
    - Incremental delivery observed across `46` SSE lines: `thinking` tokens starting at `687.6ms` (`"We"`, `" greet"`, ...), `token` chunks starting at `718.8ms` (`"Hello"`, `"!"`, ...), and `data: [DONE]` at `831.3ms`.

---

## 4. Manual `curl` Test Command

Start the API (`docker compose up api` on port `8000`), obtain a Bearer access token from `POST /api/v1/auth/login`, and call `POST /api/v1/chat/stream` with `-N` (`--no-buffer`):

### PowerShell

```powershell
$token = (Invoke-RestMethod -Method Post http://localhost:8000/api/v1/auth/login `
  -ContentType "application/json" `
  -Body '{"email":"<your-admin-email>","password":"<your-password>"}').accessToken

curl.exe -N -X POST http://localhost:8000/api/v1/chat/stream `
  -H "Authorization: Bearer $token" `
  -H "Content-Type: application/json" `
  -d '{"messages":[{"role":"user","content":"hi"}]}'
```

### Bash

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"<your-admin-email>","password":"<your-password>"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['accessToken'])")

curl -N -X POST http://localhost:8000/api/v1/chat/stream \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"hi"}]}'
```

### SSE Output Format

```text
data: {"type": "thinking", "text": "..."}

data: {"type": "token", "text": "..."}

data: {"type": "error", "text": "..."}   # only if an error occurs mid-stream

data: [DONE]
```

---

## 5. Modified Files

- [`app/api/routers/chat.py`](../app/api/routers/chat.py) — added `POST /api/v1/chat/stream`, `AsyncGroq` client, SSE framing, reasoning model parameters, disconnect/error handling, and shared helpers.
- [`tests/test_chat_api.py`](../tests/test_chat_api.py) — added 12 tests covering SSE streaming, headers, reasoning parameters/fallback, mid-stream errors, CORS, and incremental ASGI chunk delivery.
