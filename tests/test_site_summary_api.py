"""P6 tests: POST /api/v1/sites/{id}/summary with mocked Groq completions."""

import copy
import json
import uuid
from types import SimpleNamespace

import groq
import httpx
import pytest

from app.models.user import User
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import chat_service, ml_service, site_service

SITES_BASE = "/api/v1/sites"


def _status_error(
    status: int, *, body: dict | None = None, message: str = "fake error"
) -> groq.APIStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://groq.test"))
    return groq.APIStatusError(message, response=response, body=body)


def _timeout_error() -> groq.APITimeoutError:
    return groq.APITimeoutError(request=httpx.Request("POST", "https://groq.test"))


def _connection_error() -> groq.APIConnectionError:
    return groq.APIConnectionError(request=httpx.Request("POST", "https://groq.test"))


def _completion_response(content: str | None):
    msg = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeSummaryCompletions:
    def __init__(
        self,
        *,
        fail: dict[str, Exception] | None = None,
        responses: dict[str, str | None] | None = None,
        default_text: str = "Executive screening summary (demo screening data, not bankable).",
    ):
        self.fail = fail or {}
        self.responses = responses or {}
        self.default_text = default_text
        self.calls: list[dict] = []

    def create(self, *, model, messages, stream, **kwargs):
        self.calls.append(
            {
                "model": model,
                "messages": copy.deepcopy(messages),
                "stream": stream,
                **copy.deepcopy(kwargs),
            }
        )
        if model in self.fail:
            raise self.fail[model]
        content = self.responses.get(model, self.default_text)
        return _completion_response(content)


@pytest.fixture
def fake_groq(monkeypatch):
    def install(
        *,
        fail: dict[str, Exception] | None = None,
        responses: dict[str, str | None] | None = None,
        default_text: str = "Executive screening summary (demo screening data, not bankable).",
    ) -> FakeSummaryCompletions:
        completions = FakeSummaryCompletions(
            fail=fail,
            responses=responses,
            default_text=default_text,
        )
        fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        monkeypatch.setattr(chat_service, "get_client", lambda: fake)
        return completions

    return install


def _create_coxs_bazar_site(client, auth_headers) -> str:
    created = client.post(
        SITES_BASE,
        json={
            "name": "Cox's Bazar",
            "lat": 21.45,
            "lon": 91.98,
            "radius": 3000,
            "count": 30,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def test_summary_requires_auth(client):
    r = client.post(f"{SITES_BASE}/{uuid.uuid4()}/summary", json={"language": "en"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_summary_unknown_and_bad_id(client, auth_headers):
    chat_service.get_client.cache_clear()
    # Missing site must fail with 404 before touching GROQ_API_KEY.
    r_404 = client.post(
        f"{SITES_BASE}/{uuid.uuid4()}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "SITE_NOT_FOUND"

    r_422 = client.post(
        f"{SITES_BASE}/not-a-uuid/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r_422.status_code == 422


def test_summary_other_users_site_is_404(client, db, auth_headers, fake_groq):
    completions = fake_groq()
    other = User(email="other-summary@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.45, lon=91.98))

    r = client.post(
        f"{SITES_BASE}/{theirs.id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "SITE_NOT_FOUND"
    assert completions.calls == []


@pytest.mark.parametrize("bad_lang", ["fr", "es", "", 123])
def test_summary_invalid_language_is_422(client, auth_headers, fake_groq, bad_lang):
    fake_groq()
    site_id = _create_coxs_bazar_site(client, auth_headers)
    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": bad_lang},
        headers=auth_headers,
    )
    assert r.status_code == 422


def test_summary_defaults_to_english_when_body_omitted(client, auth_headers, fake_groq):
    completions = fake_groq()
    site_id = _create_coxs_bazar_site(client, auth_headers)

    r_no_body = client.post(f"{SITES_BASE}/{site_id}/summary", headers=auth_headers)
    assert r_no_body.status_code == 200, r_no_body.text
    assert r_no_body.json()["language"] == "en"

    r_empty = client.post(f"{SITES_BASE}/{site_id}/summary", json={}, headers=auth_headers)
    assert r_empty.status_code == 200, r_empty.text
    assert r_empty.json()["language"] == "en"
    assert len(completions.calls) == 2


def test_summary_english_supplied_numbers_and_caveats(client, auth_headers, fake_groq):
    completions = fake_groq(
        default_text=(
            "Cox's Bazar yields 22106.7 MWh/yr conservatively (physics CF 0.023366) and up to "
            "71764.4 MWh/yr under the ML upper-range scenario. Demo screening data, not bankable."
        )
    )
    site_id = _create_coxs_bazar_site(client, auth_headers)

    resource = client.get(f"{SITES_BASE}/{site_id}/resource", headers=auth_headers).json()
    phys_yield = client.get(f"{SITES_BASE}/{site_id}/yield", headers=auth_headers).json()
    ml_yield = client.get(f"{SITES_BASE}/{site_id}/yield/ml", headers=auth_headers).json()

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert set(body.keys()) == {
        "site_id",
        "site_name",
        "language",
        "summary",
        "model_used",
        "warnings",
        "resource",
        "physics_yield",
        "ml_yield",
        "disclaimer",
    }
    assert body["site_id"] == site_id
    assert body["site_name"] == "Cox's Bazar"
    assert body["language"] == "en"
    assert "Cox's Bazar" in body["summary"]
    assert body["model_used"] == chat_service.MODELS[0]
    assert body["disclaimer"] == DEMO_DISCLAIMER
    assert body["resource"] == resource
    assert body["physics_yield"] == phys_yield
    assert body["ml_yield"] == ml_yield
    assert len(body["warnings"]) == 1
    assert "lower, conservative" in body["warnings"][0]
    assert "upper-range scenario" in body["warnings"][0]
    assert not any("Extrapolating" in w for w in body["warnings"])

    assert len(completions.calls) == 1
    call = completions.calls[0]
    assert call["stream"] is False
    assert call["model"] == chat_service.MODELS[0]
    system_msg = call["messages"][0]["content"]
    user_msg = call["messages"][1]["content"]

    assert "Use ONLY the numbers" in system_msg
    assert "lower, conservative" in system_msg
    assert "upper-range scenario" in system_msg
    assert "demo screening data, not bankable" in system_msg
    assert "English" in system_msg

    # Verify the exact JSON numbers supplied in the prompt match the deterministic endpoints.
    payload_json = user_msg.split(":\n", 1)[1]
    supplied = json.loads(payload_json)
    assert supplied["site"]["site_id"] == site_id
    assert supplied["site"]["name"] == "Cox's Bazar"
    assert supplied["resource"] == resource
    assert supplied["physics_yield"] == phys_yield
    assert supplied["ml_yield"] == ml_yield
    assert supplied["language"] == "en"
    assert supplied["disclaimer"] == DEMO_DISCLAIMER


def test_summary_bangla_language(client, auth_headers, fake_groq):
    bn_text = (
        "কক্সবাজার সাইটের পদার্থবিজ্ঞানভিত্তিক রক্ষণশীল উৎপাদন অনুমান এবং এমএল উচ্চতর পরিস্থিতি: "
        "এটি ডেমো স্ক্রিনিং ডেটা, ব্যাংকেবল নয়।"
    )
    completions = fake_groq(default_text=bn_text)
    site_id = _create_coxs_bazar_site(client, auth_headers)

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "bn"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["language"] == "bn"
    assert body["summary"] == bn_text
    assert body["disclaimer"] == DEMO_DISCLAIMER

    call = completions.calls[0]
    system_msg = call["messages"][0]["content"]
    assert "Bangla" in system_msg
    assert "বাংলা" in system_msg
    assert "Use ONLY the numbers" in system_msg

    supplied = json.loads(call["messages"][1]["content"].split(":\n", 1)[1])
    assert supplied["language"] == "bn"


def test_summary_sirajganj_flags_extrapolating(client, auth_headers, fake_groq):
    completions = fake_groq(default_text="Sirajganj summary with extrapolation warning.")
    created = client.post(
        SITES_BASE,
        json={
            "name": "Sirajganj",
            "lat": 24.45,
            "lon": 89.70,
            "radius": 3000,
            "count": 20,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_id = created.json()["id"]

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ml_yield"]["extrapolating"] is True
    assert body["disclaimer"] == DEMO_DISCLAIMER

    artifact = ml_service.load_ml_correction()
    assert any(
        w.startswith("Extrapolating:")
        and str(body["ml_yield"]["mean_ws_ms"]) in w
        and str(artifact.training_ws_min_ms) in w
        for w in body["warnings"]
    )

    supplied = json.loads(completions.calls[0]["messages"][1]["content"].split(":\n", 1)[1])
    assert supplied["ml_yield"]["extrapolating"] is True
    assert supplied["warnings"] == body["warnings"]


def test_summary_zero_turbines_includes_warning(client, auth_headers, fake_groq):
    fake_groq()
    site_id = _create_coxs_bazar_site(client, auth_headers)
    cleared = client.put(f"{SITES_BASE}/{site_id}/turbines", json=[], headers=auth_headers)
    assert cleared.status_code == 200

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["physics_yield"]["n_turbines"] == 0
    assert body["physics_yield"]["physics_aep_mwh"] == 0.0
    assert any("n_turbines=0" in w for w in body["warnings"])


def test_summary_without_groq_key_is_503(client, auth_headers):
    site_id = _create_coxs_bazar_site(client, auth_headers)
    chat_service.get_client.cache_clear()
    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


@pytest.mark.parametrize("status", [404, 429, 500, 502, 503])
def test_summary_busy_or_missing_model_falls_back(client, auth_headers, fake_groq, status):
    completions = fake_groq(fail={chat_service.MODELS[0]: _status_error(status)})
    site_id = _create_coxs_bazar_site(client, auth_headers)

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model_used"] == chat_service.MODELS[1]
    assert [c["model"] for c in completions.calls] == chat_service.MODELS[:2]


def test_summary_400_decommissioned_and_timeout_fall_back(
    client, auth_headers, fake_groq, caplog
):
    import logging

    decomm = _status_error(
        400,
        body={"error": {"code": "model_decommissioned", "message": "Model retired"}},
        message="model_decommissioned",
    )
    completions = fake_groq(
        fail={
            chat_service.MODELS[0]: decomm,
            chat_service.MODELS[1]: _timeout_error(),
        },
        default_text="SECRET_SUMMARY_TEXT",
    )
    site_id = _create_coxs_bazar_site(client, auth_headers)

    with caplog.at_level(logging.INFO, logger="app.services.summary_service"):
        r = client.post(
            f"{SITES_BASE}/{site_id}/summary",
            json={"language": "en"},
            headers=auth_headers,
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model_used"] == chat_service.MODELS[2]
    assert [c["model"] for c in completions.calls] == chat_service.MODELS
    answered = [rec for rec in caplog.records if rec.getMessage() == "summary answered"]
    assert len(answered) == 1
    assert getattr(answered[0], "model", None) == chat_service.MODELS[2]
    assert all("SECRET_SUMMARY_TEXT" not in rec.getMessage() for rec in caplog.records)


def test_summary_connection_error_and_blank_content_fall_back(client, auth_headers, fake_groq):
    completions = fake_groq(
        fail={chat_service.MODELS[0]: _connection_error()},
        responses={chat_service.MODELS[1]: "   "},
        default_text="Fallback summary from third model.",
    )
    site_id = _create_coxs_bazar_site(client, auth_headers)

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model_used"] == chat_service.MODELS[2]
    assert body["summary"] == "Fallback summary from third model."
    assert [c["model"] for c in completions.calls] == chat_service.MODELS


def test_summary_all_models_busy_is_503(client, auth_headers, fake_groq):
    fake_groq(fail={m: _status_error(503) for m in chat_service.MODELS})
    site_id = _create_coxs_bazar_site(client, auth_headers)

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_summary_non_retryable_error_is_502_without_fallback(client, auth_headers, fake_groq):
    completions = fake_groq(fail={m: _status_error(401) for m in chat_service.MODELS})
    site_id = _create_coxs_bazar_site(client, auth_headers)

    r = client.post(
        f"{SITES_BASE}/{site_id}/summary",
        json={"language": "en"},
        headers=auth_headers,
    )
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"
    assert len(completions.calls) == 1
