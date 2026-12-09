"""POST /api/v1/chat and /api/v1/chat/stream. Groq is replaced by fake clients."""

import asyncio
import json
from types import SimpleNamespace

import groq
import httpx
import pytest

from app.api.routers import chat as chat_router
from app.core.config import get_settings

URL = "/api/v1/chat"
STREAM_URL = "/api/v1/chat/stream"
BODY = {"messages": [{"role": "user", "content": "hi"}]}


def _chunk(text: str | None, *, reasoning: str | None = None, x_error: str | None = None):
    delta = SimpleNamespace(content=text, reasoning=reasoning)
    x_groq = SimpleNamespace(error=x_error) if x_error is not None else None
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], x_groq=x_groq)


def _status_error(status: int) -> groq.APIStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://groq.test"))
    return groq.APIStatusError("fake error", response=response, body=None)


class FakeCompletions:
    def __init__(self, fail: dict[str, int]):
        self.fail = fail  # model -> HTTP status to raise
        self.calls: list[dict] = []

    def create(self, *, model, messages, stream, **kwargs):
        self.calls.append({"model": model, "messages": messages, "stream": stream, **kwargs})
        if model in self.fail:
            raise _status_error(self.fail[model])
        return iter([_chunk(None), _chunk("Hi "), _chunk("there!")])


@pytest.fixture
def fake_groq(monkeypatch):
    def install(fail: dict[str, int] | None = None) -> FakeCompletions:
        completions = FakeCompletions(fail or {})
        fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        monkeypatch.setattr(chat_router, "_client", lambda: fake)
        return completions

    return install


def test_requires_auth(client, db):
    r = client.post(URL, json=BODY)
    assert r.status_code == 401


def test_without_key_is_503(client, auth_headers):
    chat_router._client.cache_clear()
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_streams_reply_with_system_prompt(client, auth_headers, fake_groq):
    completions = fake_groq()
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert r.text == "Hi there!"
    sent = completions.calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert sent[1:] == [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("status", [429, 503])
def test_busy_model_falls_back(client, auth_headers, fake_groq, status):
    completions = fake_groq(fail={chat_router.MODELS[0]: status})
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert [c["model"] for c in completions.calls] == chat_router.MODELS[:2]


def test_all_busy_is_503(client, auth_headers, fake_groq):
    fake_groq(fail={m: 503 for m in chat_router.MODELS})
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_wrong_key_is_502_without_fallback(client, auth_headers, fake_groq):
    completions = fake_groq(fail={m: 401 for m in chat_router.MODELS})
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"
    assert len(completions.calls) == 1


def test_bad_role_is_422(client, auth_headers, fake_groq):
    fake_groq()
    r = client.post(
        URL, json={"messages": [{"role": "system", "content": "x"}]}, headers=auth_headers
    )
    assert r.status_code == 422


# --- /api/v1/chat/stream (SSE) -----------------------------------------------------


class FakeAsyncStream:
    def __init__(self, chunks: list, mid_error: Exception | None = None):
        self._chunks = list(chunks)
        self._mid_error = mid_error
        self.closed = False

    async def __aiter__(self):
        for idx, chunk in enumerate(self._chunks):
            yield chunk
            if idx == 0 and self._mid_error is not None:
                raise self._mid_error

    async def close(self):
        self.closed = True


class FakeAsyncCompletions:
    def __init__(
        self,
        fail: dict[str, int] | None = None,
        chunks: list | None = None,
        mid_error: Exception | None = None,
    ):
        self.fail = fail or {}
        self.chunks = (
            chunks
            if chunks is not None
            else [
                _chunk(None),
                _chunk(None, reasoning="Think\nstep"),
                _chunk("Hi "),
                _chunk("there!\nnext"),
            ]
        )
        self.mid_error = mid_error
        self.calls: list[dict] = []
        self.streams: list[FakeAsyncStream] = []

    async def create(self, *, model, messages, stream, **kwargs):
        self.calls.append({"model": model, "messages": messages, "stream": stream, **kwargs})
        if model in self.fail:
            raise _status_error(self.fail[model])
        fake_stream = FakeAsyncStream(self.chunks, mid_error=self.mid_error)
        self.streams.append(fake_stream)
        return fake_stream


@pytest.fixture
def fake_async_groq(monkeypatch):
    def install(
        fail: dict[str, int] | None = None,
        chunks: list | None = None,
        mid_error: Exception | None = None,
    ) -> FakeAsyncCompletions:
        completions = FakeAsyncCompletions(fail=fail, chunks=chunks, mid_error=mid_error)
        fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        monkeypatch.setattr(chat_router, "_async_client", lambda: fake)
        return completions

    return install


def _parse_sse(raw: str) -> list[dict | str]:
    assert raw.endswith("\n\n")
    events: list[dict | str] = []
    for frame in raw.strip("\n").split("\n\n"):
        assert frame.startswith("data: ")
        payload = frame.removeprefix("data: ")
        events.append(payload if payload == "[DONE]" else json.loads(payload))
    return events


def test_stream_requires_auth(client, db):
    r = client.post(STREAM_URL, json=BODY)
    assert r.status_code == 401


def test_stream_without_key_is_503(client, auth_headers):
    chat_router._async_client.cache_clear()
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_stream_sse_thinking_tokens_and_headers(client, auth_headers, fake_async_groq):
    completions = fake_async_groq()
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["x-accel-buffering"] == "no"

    assert _parse_sse(r.text) == [
        {"type": "thinking", "text": "Think\nstep"},
        {"type": "token", "text": "Hi "},
        {"type": "token", "text": "there!\nnext"},
        "[DONE]",
    ]
    call = completions.calls[0]
    assert call["model"] == "openai/gpt-oss-120b"
    assert call["stream"] is True
    assert call["reasoning_effort"] == "low"
    assert call["include_reasoning"] is True
    assert call["messages"][0] == {"role": "system", "content": chat_router.SYSTEM_PROMPT}
    assert call["messages"][1:] == [{"role": "user", "content": "hi"}]
    assert completions.streams[0].closed is True


@pytest.mark.parametrize("status", [429, 503])
def test_stream_busy_model_falls_back(client, auth_headers, fake_async_groq, status):
    completions = fake_async_groq(fail={chat_router.MODELS[0]: status})
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert [c["model"] for c in completions.calls] == chat_router.MODELS[:2]
    assert completions.calls[0]["reasoning_effort"] == "low"
    assert completions.calls[0]["include_reasoning"] is True
    assert "reasoning_effort" not in completions.calls[1]
    assert "include_reasoning" not in completions.calls[1]


def test_stream_all_busy_is_503(client, auth_headers, fake_async_groq):
    fake_async_groq(fail={m: 503 for m in chat_router.MODELS})
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_stream_wrong_key_is_502_without_fallback(client, auth_headers, fake_async_groq):
    completions = fake_async_groq(fail={m: 401 for m in chat_router.MODELS})
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"
    assert len(completions.calls) == 1


def test_stream_mid_stream_error_emits_error_event(client, auth_headers, fake_async_groq):
    err = groq.APIConnectionError(request=httpx.Request("POST", "https://groq.test"))
    completions = fake_async_groq(chunks=[_chunk("Part 1"), _chunk("Part 2")], mid_error=err)
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events[0] == {"type": "token", "text": "Part 1"}
    assert isinstance(events[1], dict)
    assert events[1]["type"] == "error"
    assert events[1]["text"]
    assert events[2] == "[DONE]"
    assert completions.streams[0].closed is True


def test_stream_x_groq_error_emits_error_event(client, auth_headers, fake_async_groq):
    err_chunk = SimpleNamespace(choices=[], x_groq=SimpleNamespace(error="rate_limit_exceeded"))
    fake_async_groq(chunks=[_chunk("Part 1"), err_chunk])
    r = client.post(STREAM_URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert _parse_sse(r.text) == [
        {"type": "token", "text": "Part 1"},
        {"type": "error", "text": "rate_limit_exceeded"},
        "[DONE]",
    ]


def test_stream_bad_role_is_422(client, auth_headers, fake_async_groq):
    fake_async_groq()
    r = client.post(
        STREAM_URL,
        json={"messages": [{"role": "system", "content": "x"}]},
        headers=auth_headers,
    )
    assert r.status_code == 422


def test_stream_cors_allows_configured_origin(client, auth_headers, fake_async_groq):
    fake_async_groq()
    origin = get_settings().cors_origins[0]
    r = client.post(STREAM_URL, json=BODY, headers={**auth_headers, "Origin": origin})
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == origin


def test_stream_delivers_chunks_incrementally(app, auth_headers, monkeypatch):
    gate = asyncio.Event()

    class GatedStream:
        def __init__(self):
            self.closed = False

        async def __aiter__(self):
            yield _chunk(None, reasoning="Step 1")
            await gate.wait()
            yield _chunk("Hello")

        async def close(self):
            self.closed = True

    gated_stream = GatedStream()

    async def create(**_kwargs):
        return gated_stream

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(chat_router, "_async_client", lambda: fake)

    async def exercise() -> list[bytes]:
        body = json.dumps(BODY).encode()
        sent: asyncio.Queue[dict] = asyncio.Queue()
        request_sent = False
        disconnected = asyncio.Event()

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict):
            await sent.put(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": STREAM_URL,
            "raw_path": STREAM_URL.encode(),
            "query_string": b"",
            "headers": [
                (b"host", b"testserver"),
                (b"content-type", b"application/json"),
                (b"authorization", auth_headers["Authorization"].encode()),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        task = asyncio.create_task(app(scope, receive, send))
        try:
            start = await asyncio.wait_for(sent.get(), timeout=2.0)
            assert start["type"] == "http.response.start"
            assert start["status"] == 200

            # First SSE frame must arrive while the second Groq chunk is still blocked on `gate`.
            first = await asyncio.wait_for(sent.get(), timeout=2.0)
            assert first["type"] == "http.response.body"
            assert first["body"] == b'data: {"type": "thinking", "text": "Step 1"}\n\n'
            assert first.get("more_body", True) is True

            gate.set()

            chunks = [first["body"]]
            while True:
                msg = await asyncio.wait_for(sent.get(), timeout=2.0)
                if msg["type"] == "http.response.body":
                    if msg["body"]:
                        chunks.append(msg["body"])
                    if not msg.get("more_body", False):
                        break
            disconnected.set()
            await asyncio.wait_for(task, timeout=2.0)
            return chunks
        finally:
            gate.set()
            disconnected.set()
            if not task.done():
                task.cancel()

    received = asyncio.run(exercise())
    assert gated_stream.closed is True
    assert received == [
        b'data: {"type": "thinking", "text": "Step 1"}\n\n',
        b'data: {"type": "token", "text": "Hello"}\n\n',
        b"data: [DONE]\n\n",
    ]
