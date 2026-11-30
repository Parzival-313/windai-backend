"""POST /api/v1/chat. Groq is replaced by a fake client — no network, no key needed."""

from types import SimpleNamespace

import groq
import httpx
import pytest

from app.api.routers import chat as chat_router

URL = "/api/v1/chat"
BODY = {"messages": [{"role": "user", "content": "hi"}]}


def _chunk(text: str | None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])


def _status_error(status: int) -> groq.APIStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://groq.test"))
    return groq.APIStatusError("fake error", response=response, body=None)


class FakeCompletions:
    def __init__(self, fail: dict[str, int]):
        self.fail = fail  # model -> HTTP status to raise
        self.calls: list[dict] = []

    def create(self, *, model, messages, stream):
        self.calls.append({"model": model, "messages": messages})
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
