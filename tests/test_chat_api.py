"""POST /api/v1/chat. Gemini is replaced by a fake client — no network, no key needed."""

from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from app.api.routers import chat as chat_router

URL = "/api/v1/chat"
BODY = {"messages": [{"role": "user", "content": "hi"}]}


class FakeModels:
    def __init__(self, busy: set[str]):
        self.busy = busy
        self.calls: list[str] = []

    def generate_content_stream(self, *, model, contents, config):
        self.calls.append(model)
        if model in self.busy:
            raise genai_errors.APIError(503, {"error": {"message": "high demand"}})
        return iter([SimpleNamespace(text="Hi "), SimpleNamespace(text="there!")])


@pytest.fixture
def fake_gemini(monkeypatch):
    def install(busy: set[str] = frozenset()):
        models = FakeModels(set(busy))
        monkeypatch.setattr(chat_router, "_client", lambda: SimpleNamespace(models=models))
        return models

    return install


def test_requires_auth(client, db):
    r = client.post(URL, json=BODY)
    assert r.status_code == 401


def test_without_key_is_503(client, auth_headers):
    chat_router._client.cache_clear()
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_streams_reply(client, auth_headers, fake_gemini):
    fake_gemini()
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert r.text == "Hi there!"


def test_busy_model_falls_back(client, auth_headers, fake_gemini):
    models = fake_gemini(busy={chat_router.MODELS[0]})
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 200
    assert models.calls == chat_router.MODELS[:2]


def test_all_busy_is_503(client, auth_headers, fake_gemini):
    fake_gemini(busy=set(chat_router.MODELS))
    r = client.post(URL, json=BODY, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_bad_role_is_422(client, auth_headers, fake_gemini):
    fake_gemini()
    r = client.post(
        URL, json={"messages": [{"role": "system", "content": "x"}]}, headers=auth_headers
    )
    assert r.status_code == 422
