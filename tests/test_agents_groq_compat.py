"""Regressions found in the first real-Groq run (runbook A5/A10). No network: pure functions and
scripted fakes.

- the number guard read "–12,802,679,984.01" (en dash) as +12802679984.01 and "EIA-923" as 923;
- Groq rejects a strict tool whose schema has no properties (the handoffs, list_sites);
- smolagents' tool_choice="required" made Groq answer 400 when the model replied in text;
- provider errors escaped as a bare 500 instead of a typed error;
- a rejected deep-analysis commentary had no second chance.
"""

import contextlib

import pytest

from app.agents import common
from app.core.errors import AgentModelError
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import advisor_insight, chat_service


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("NPV of \u201312,802,679,984.01 BDT", [-12802679984.01]),
        ("NPV is -16,690,679,984.01", [-16690679984.01]),
        ("IRR is \u22129.31 %", [-9.31]),
        ("\u20139.3 at the start", [-9.3]),
        ("(-4.5%)", [-4.5]),
        ("peers from US EIA\u2011923 and EIA-923", []),
        ("30 g36 turbines on gpt-oss-120b", [30.0]),
        ("range 15.58 %\u201327.96 %", [15.58, 27.96]),
        ("range 0.156 - 0.280", [0.156, 0.28]),
        ("104\u202f083 MWh and 3\u00a0600 kW", [104083.0, 3600.0]),
        ("in 2026, 69,622.2 MWh.", [2026.0, 69622.2]),
    ],
)
def test_extract_numbers_reads_signs_ranges_and_codes(text, expected):
    assert common.extract_numbers(text) == expected


def test_guard_accepts_typographic_minus_but_not_a_flipped_sign():
    facts = [{"physics_npv_bdt": -12802679984.01}]
    assert common.unsupported_numbers("NPV \u201312,802,679,984.01 (EIA-923 peers)", facts) == []
    assert common.unsupported_numbers("NPV 12,802,679,984.01", facts) == [12802679984.01]
    # negatives are checked too (they used to be skipped by the `x < 10` filter)
    assert common.unsupported_numbers("NPV -999,999", facts) == [-999999.0]


def test_handoff_tools_without_arguments_are_not_strict():
    pytest.importorskip("agents")
    from agents import Agent

    from app.agents import handoff_agent

    triage = handoff_agent.build_triage(None, None)
    assert triage.handoffs and all(h.strict_json_schema is False for h in triage.handoffs)
    for h in triage.handoffs:
        assert h.input_json_schema.get("properties") == {}
    specialists = [o for o in _agents_in(triage) if isinstance(o, Agent)]
    tools = {t.name: t.strict_json_schema for a in specialists for t in a.tools}
    assert tools["list_sites"] is False
    assert tools["estimate_yield"] is True  # tools with arguments stay strict


def _agents_in(triage):
    import gc

    from agents import Agent

    names = {h.agent_name for h in triage.handoffs}
    return [o for o in gc.get_objects() if isinstance(o, Agent) and o.name in names]


def test_smolagents_model_uses_auto_tool_choice(monkeypatch):
    pytest.importorskip("smolagents")
    from app.agents import anomaly_agent

    monkeypatch.setattr(common, "require_groq", lambda: ("gsk_test", "some-model"))
    model, name = anomaly_agent.build_model()
    assert name == "some-model"
    assert model.kwargs.get("tool_choice") == "auto"
    assert model.retryer.max_attempts == 1  # no minutes-long silent waits on a 429
    assert model.client.max_retries == 0


class _ProviderError(Exception):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def _wrapped(inner: Exception) -> Exception:
    try:
        try:
            raise inner
        except Exception as exc:
            raise RuntimeError("framework wrapper") from exc
    except RuntimeError as outer:
        return outer


def test_model_error_maps_rate_limit_to_chat_unavailable():
    err = common.model_error(_wrapped(_ProviderError("Too Many Requests", 429)))
    assert isinstance(err, chat_service.ChatUnavailableError)
    assert err.code == "CHAT_UNAVAILABLE" and err.status_code == 503


def test_model_error_maps_bad_request_to_agent_model_error():
    err = common.model_error(_wrapped(_ProviderError("Tool choice is required", 400)))
    assert isinstance(err, AgentModelError)
    assert err.code == "AGENT_MODEL_ERROR" and err.status_code == 502
    assert err.details["provider_status"] == 400
    assert "Tool choice is required" in err.details["reason"]


def test_explain_provider_failure_is_typed_not_500(
    client, auth_headers, db, admin_user, monkeypatch
):
    pytest.importorskip("smolagents")
    from smolagents import Model

    from app.agents import anomaly_agent
    from app.services import site_service

    cox = {s.name: s.id for s, _ in site_service.seed_bd_sites(db, admin_user)}["Cox's Bazar"]

    class Failing(Model):
        def __init__(self):
            super().__init__(model_id="fake")

        def generate(self, *a, **kw):
            raise _ProviderError("Tool choice is required, but model did not call a tool", 400)

    monkeypatch.setattr(anomaly_agent, "build_model", lambda *_: (Failing(), "fake"))
    r = client.post(
        "/api/v1/anomaly-lab/explain",
        json={"site_id": str(cox), "scenario": "spike"},
        headers=auth_headers,
    )
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "AGENT_MODEL_ERROR"


FACTS = [{"physics_npv_bdt": -12802679984.01, "disclaimer": DEMO_DISCLAIMER}]


def test_insight_gets_one_corrective_retry():
    replies = iter(["NPV is 555,555.", f"NPV is \u201312,802,679,984.01. {DEMO_DISCLAIMER}"])
    seen = []

    def complete(messages):
        seen.append(messages)
        return next(replies), "fake-model"

    out = advisor_insight.build_insight(kind="financial", facts=FACTS, complete=complete)
    assert out.status == "ok" and "12,802,679,984.01" in out.text
    assert len(seen) == 2
    feedback = seen[1][-1]["content"]
    assert "disclaimer" in feedback and "555555" in feedback


def test_insight_still_fails_after_the_retry():
    def complete(messages):
        return "NPV is 555,555.", "fake-model"

    out = advisor_insight.build_insight(kind="financial", facts=FACTS, complete=complete)
    assert out.status == "failed" and out.error_code == "AGENT_OUTPUT_INVALID"
    assert out.text is None and out.model_used == "fake-model"


def test_network_failure_is_chat_unavailable():
    import ssl

    err = common.model_error(_wrapped(ssl.SSLWantReadError("The operation did not complete")))
    assert isinstance(err, chat_service.ChatUnavailableError)


def test_explain_missing_disclaimer_gets_one_corrective_retry(
    client, auth_headers, db, admin_user, monkeypatch
):
    pytest.importorskip("smolagents")
    from smolagents import Model
    from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction

    from app.agents import anomaly_agent
    from app.services import site_service

    cox = {s.name: s.id for s, _ in site_service.seed_bd_sites(db, admin_user)}["Cox's Bazar"]

    def tc(name, args):
        fn = ChatMessageToolCallFunction(name=name, arguments=args)
        call = ChatMessageToolCall(id=f"id-{name}", type="function", function=fn)
        return ChatMessage(role="assistant", content=None, tool_calls=[call])

    class Fake(Model):
        def __init__(self):
            super().__init__(model_id="fake")
            self.step = 0

        def generate(self, messages, *a, **kw):
            self.step += 1
            if self.step == 1:
                return tc("simulate_anomalies", {"site": "Cox's Bazar", "scenario": "spike"})
            if self.step == 2:
                return tc("final_answer", {"answer": "This data is simulated. All fine."})
            return tc("final_answer", {"answer": f"This data is simulated. {DEMO_DISCLAIMER}"})

    fake = Fake()
    monkeypatch.setattr(anomaly_agent, "build_model", lambda *_: (fake, "fake"))
    r = client.post(
        "/api/v1/anomaly-lab/explain",
        json={"site_id": str(cox), "scenario": "spike"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert fake.step == 3 and r.json()["explanation"].endswith(DEMO_DISCLAIMER)


def test_fallback_moves_on_only_when_a_model_is_unavailable(monkeypatch):
    monkeypatch.setattr(chat_service, "get_models", lambda: ["first", "second", "third"])
    tried = []

    def attempt(model, name):
        tried.append(name)
        if name == "first":
            raise chat_service.ChatUnavailableError("429")
        return f"answer from {name}"

    out = common.with_model_fallback(lambda name: (object(), name), attempt)
    assert out == "answer from second" and tried == ["first", "second"]

    # anything but "unavailable" is final: no other model is tried
    tried.clear()

    def bad(model, name):
        tried.append(name)
        raise AgentModelError("bad request")

    with pytest.raises(AgentModelError):
        common.with_model_fallback(lambda name: (object(), name), bad)
    assert tried == ["first"]

    # every model unavailable -> the last 503
    with pytest.raises(chat_service.ChatUnavailableError):
        common.with_model_fallback(
            lambda name: (object(), name),
            lambda m, n: (_ for _ in ()).throw(chat_service.ChatUnavailableError(n)),
        )


def test_explain_falls_back_to_the_next_model_on_429(
    client, auth_headers, db, admin_user, monkeypatch
):
    pytest.importorskip("smolagents")
    from smolagents import Model
    from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction

    from app.agents import anomaly_agent
    from app.services import site_service

    cox = {s.name: s.id for s, _ in site_service.seed_bd_sites(db, admin_user)}["Cox's Bazar"]

    def tc(name, args):
        fn = ChatMessageToolCallFunction(name=name, arguments=args)
        call = ChatMessageToolCall(id=f"id-{name}", type="function", function=fn)
        return ChatMessage(role="assistant", content=None, tool_calls=[call])

    class Limited(Model):
        def __init__(self):
            super().__init__(model_id="limited")

        def generate(self, *a, **kw):
            raise _ProviderError("Rate limit reached", 429)

    class Works(Model):
        def __init__(self):
            super().__init__(model_id="works")
            self.step = 0

        def generate(self, *a, **kw):
            self.step += 1
            if self.step == 1:
                return tc("simulate_anomalies", {"site": "Cox's Bazar", "scenario": "spike"})
            return tc("final_answer", {"answer": f"This data is simulated. {DEMO_DISCLAIMER}"})

    monkeypatch.setattr(chat_service, "get_models", lambda: ["limited-model", "backup-model"])
    built = {"limited-model": Limited(), "backup-model": Works()}
    monkeypatch.setattr(anomaly_agent, "build_model", lambda name=None: (built[name], name))
    r = client.post(
        "/api/v1/anomaly-lab/explain",
        json={"site_id": str(cox), "scenario": "spike"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model_used"] == "backup-model"
    assert [c["tool"] for c in body["tools_called"]] == ["simulate_anomalies"]  # fresh record


def test_fallback_also_covers_a_malformed_tool_call_but_no_other_bad_request(monkeypatch):
    monkeypatch.setattr(chat_service, "get_models", lambda: ["first", "second"])

    def run(message):
        tried = []

        def attempt(model, name):
            tried.append(name)
            if name == "first":
                raise common.model_error(_wrapped(_ProviderError(message, 400)))
            return "ok"

        with contextlib.suppress(AgentModelError):
            common.with_model_fallback(lambda name: (object(), name), attempt)
        return tried

    assert run("Error code: 400 - Failed to call a function. Please adjust your prompt.") == [
        "first",
        "second",
    ]
    assert run("Error code: 400 - invalid JSON schema for tool x") == ["first"]
