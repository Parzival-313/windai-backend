"""PydanticAI, OpenAI Agents SDK and smolagents with scripted fake models (no Groq).

The fake models decide which tool to call; the tools are the real ToolBox over the real services,
so these tests check wiring, routing, ownership, honest errors and the deterministic output guards.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.agents import anomaly_agent, common, handoff_agent, pydantic_agent
from app.agents.common import RunRecord
from app.core import security
from app.models.user import User
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import site_service

pytest.importorskip("pydantic_ai")
pytest.importorskip("agents")
pytest.importorskip("smolagents")

PATHS = {
    "analyze": "/api/v1/agents/analyze",
    "handoff": "/api/v1/chat/handoff",
    "explain": "/api/v1/anomaly-lab/explain",
}


@pytest.fixture
def cox(db, admin_user):
    sites = {s.name: s.id for s, _ in site_service.seed_bd_sites(db, admin_user)}
    return sites["Cox's Bazar"]


def _tool_results(text: str) -> list[dict]:
    return [json.loads(m) for m in re.findall(r"\{.*\}", text, flags=re.S) if m.startswith("{")]


# ---------------------------------------------------------------- pure guards (no model at all)


def test_numbers_guard_accepts_tool_numbers_and_rejects_invented_ones():
    record = RunRecord()
    record.add("estimate_yield", True, result={"physics": {"aep_mwh": 12345.6}})
    assert common.unsupported_numbers("AEP is 12,345.6 MWh in 2026.", record.results) == []
    assert common.unsupported_numbers("AEP is 99999 MWh.", record.results) == [99999.0]


def test_guard_requires_disclaimer_when_tools_were_used():
    record = RunRecord()
    record.add("estimate_yield", True, result={"x": 1})
    with pytest.raises(Exception, match="disclaimer"):
        common.guard_answer("All good.", record, require_numbers_from_tools=False)
    common.guard_answer(f"All good. {DEMO_DISCLAIMER}", record, require_numbers_from_tools=False)


def test_all_tools_failing_is_a_tool_failure():
    record = RunRecord()
    record.add("estimate_yield", False, "SITE_NOT_FOUND")
    with pytest.raises(Exception) as exc:
        record.require_some_success()
    assert getattr(exc.value, "code", "") == "TOOL_FAILURE"


def test_codeagent_is_never_used_in_app():
    pattern = re.compile(r"import[^\n]*\bCodeAgent\b|\bCodeAgent\s*\(|smolagents\.CodeAgent")
    hits = [str(p) for p in Path("app").rglob("*.py") if pattern.search(p.read_text())]
    assert hits == [], f"CodeAgent is used in: {hits}"


def test_dspy_is_not_imported_by_the_api():
    code = "import sys; sys.path.insert(0, '.'); import app.main; print('dspy' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "JWT_SECRET": "x" * 40},
    )
    assert out.stdout.strip().endswith("False"), out.stderr[-300:]


# ---------------------------------------------------------------------------- PydanticAI


def _pydantic_model(site_name: str, *, lie: bool = False):
    from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    def fn(messages, info):
        returns = [
            p for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)
        ]
        if not returns:
            return ModelResponse(
                parts=[ToolCallPart("estimate_yield", {"site": site_name}, tool_call_id="c1")]
            )
        data = next(
            (r.content for r in returns if isinstance(r.content, dict) and "ml" in r.content),
            None,
        )
        if data is None:  # the tool failed: a model that ignores the error and invents a brief
            zero = {
                "mean_ws_ms": 0.0,
                "corrected_aep_mwh": 0.0,
                "range_cf": {"low": 0.0, "high": 0.0},
            }
            data = {
                "ml": zero,
                "physics": {"physics_aep_mwh": 0.0, "physics_cf": 0.0},
                "extrapolating": False,
            }
        ml, phys = data["ml"], data["physics"]
        brief = {
            "site_name": site_name,
            "mean_ws_ms": ml["mean_ws_ms"],
            "physics_aep_mwh": 1.0 if lie else phys["physics_aep_mwh"],
            "physics_cf": phys["physics_cf"],
            "ml_aep_mwh": ml["corrected_aep_mwh"],
            "ml_cf_low": ml["range_cf"]["low"],
            "ml_cf_high": ml["range_cf"]["high"],
            "extrapolating": data["extrapolating"],
            "caveats": ["screening only"],
            "summary": f"Baseline vs upper range. {DEMO_DISCLAIMER}",
        }
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, brief, tool_call_id="c2")]
        )

    return FunctionModel(fn)


def test_pydantic_brief_matches_tool_numbers(client, auth_headers, cox, monkeypatch):
    monkeypatch.setattr(
        pydantic_agent, "build_model", lambda *_: (_pydantic_model("Cox's Bazar"), "fake-model")
    )
    r = client.post(
        PATHS["analyze"], json={"question": "Brief me", "site_id": str(cox)}, headers=auth_headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    y = client.get(f"/api/v1/sites/{cox}/yield", headers=auth_headers).json()
    assert body["brief"]["physics_aep_mwh"] == pytest.approx(y["physics_aep_mwh"], rel=1e-6)
    assert body["tools_called"][0] == {"tool": "estimate_yield", "ok": True, "error_code": None}
    assert body["model_used"] == "fake-model"


def test_pydantic_rejects_an_invented_number(client, auth_headers, cox, monkeypatch):
    monkeypatch.setattr(
        pydantic_agent, "build_model", lambda *_: (_pydantic_model("Cox's Bazar", lie=True), "m")
    )
    r = client.post(PATHS["analyze"], json={"question": "Brief me"}, headers=auth_headers)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "AGENT_OUTPUT_INVALID"


def test_pydantic_unknown_site_is_a_tool_failure(client, auth_headers, cox, monkeypatch):
    monkeypatch.setattr(
        pydantic_agent, "build_model", lambda *_: (_pydantic_model("No Such Site"), "m")
    )
    r = client.post(PATHS["analyze"], json={"question": "Brief me"}, headers=auth_headers)
    assert r.status_code == 502
    assert r.json()["error"]["code"] in {"TOOL_FAILURE", "AGENT_OUTPUT_INVALID"}


def test_agent_routes_need_auth_and_hide_other_users_sites(client, auth_headers, db, cox):
    for key, body in {
        "analyze": {"question": "x"},
        "handoff": {"messages": [{"role": "user", "content": "x"}]},
        "explain": {"site_id": str(cox)},
    }.items():
        assert client.post(PATHS[key], json=body).status_code == 401
    other = User(email="o@example.com", password_hash=security.hash_password("another-good-pw1"))
    db.add(other)
    db.commit()
    foreign = site_service.seed_bd_sites(db, other)[0][0].id
    for key, body in {
        "analyze": {"question": "x", "site_id": str(foreign)},
        "handoff": {"messages": [{"role": "user", "content": "x"}], "site_id": str(foreign)},
        "explain": {"site_id": str(foreign)},
    }.items():
        r = client.post(PATHS[key], json=body, headers=auth_headers)
        assert r.status_code == 404, (key, r.text)


def test_missing_groq_key_is_chat_unavailable(client, auth_headers, cox, monkeypatch):
    # Set it empty, not deleted: a deleted variable falls back to the developer's .env file,
    # which may hold a real key (and the test would then call Groq).
    monkeypatch.setenv("GROQ_API_KEY", "")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        for key, body in {
            "analyze": {"question": "x"},
            "handoff": {"messages": [{"role": "user", "content": "x"}]},
            "explain": {"site_id": str(cox)},
        }.items():
            r = client.post(PATHS[key], json=body, headers=auth_headers)
            assert r.status_code == 503, (key, r.text)
            assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------- OpenAI Agents SDK


def _handoff_model(routes: dict[str, tuple[str, dict]], *, tool_args_override=None):
    """Triage hands off by keyword; the specialist calls one tool then answers from its result."""
    from agents import ModelResponse, Usage
    from agents.models.interface import Model
    from openai.types.responses import (
        ResponseFunctionToolCall,
        ResponseOutputMessage,
        ResponseOutputText,
    )

    def text(msg: str) -> ModelResponse:
        item = ResponseOutputMessage(
            id="m",
            role="assistant",
            status="completed",
            type="message",
            content=[ResponseOutputText(text=msg, type="output_text", annotations=[])],
        )
        return ModelResponse(output=[item], usage=Usage(), response_id=None)

    def call(name: str, args: dict, prefix: str = "h-") -> ModelResponse:
        item = ResponseFunctionToolCall(
            id="f",
            call_id=f"{prefix}{name}",
            name=name,
            arguments=json.dumps(args),
            type="function_call",
        )
        return ModelResponse(output=[item], usage=Usage(), response_id=None)

    class Fake(Model):
        async def get_response(
            self,
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            tracing,
            *,
            previous_response_id=None,
            conversation_id=None,
            prompt=None,
        ):
            items = input if isinstance(input, list) else [{"role": "user", "content": input}]
            outputs = [
                i
                for i in items
                if isinstance(i, dict)
                and i.get("type") == "function_call_output"
                and str(i.get("call_id", "")).startswith("t-")
            ]
            last_user = next(
                (
                    str(i.get("content"))
                    for i in reversed(items)
                    if isinstance(i, dict) and i.get("role") == "user"
                ),
                "",
            )
            if "triage agent" in (system_instructions or ""):
                for kw, (agent_name, _) in routes.items():
                    if kw in last_user.lower():
                        tool = next(h.tool_name for h in handoffs if agent_name in h.tool_name)
                        return call(tool, {})
                return text(f"Out of scope. {DEMO_DISCLAIMER}")
            if not outputs:
                # the specialist's tool: pick by instructions
                for kw, (_agent_name, args) in routes.items():
                    if kw in last_user.lower():
                        return call(args["tool"], args["args"], "t-")
            last = outputs[-1]["output"] if outputs else "{}"
            return text(f"Result: {last[:400]} {DEMO_DISCLAIMER}")

        def stream_response(self, *a, **k):
            raise NotImplementedError

    return Fake()


def _handoff_routes(cox):
    return {
        "yield": ("site_agent", {"tool": "estimate_yield", "args": {"site": "Cox's Bazar"}}),
        "ranking": (
            "analytics_agent",
            {"tool": "lake_rank", "args": {"metric": "mean_ws_ms", "state": "BD"}},
        ),
        "irr": ("finance_agent", {"tool": "site_finance", "args": {"site": "Cox's Bazar"}}),
        "unknown site": (
            "site_agent",
            {"tool": "estimate_yield", "args": {"site": "Nowhere Town"}},
        ),
    }


@pytest.mark.parametrize(
    ("question", "agent", "tool"),
    [
        ("what is the yield of my site", "site_agent", "estimate_yield"),
        ("show a ranking of BD sites", "analytics_agent", "lake_rank"),
        ("what is the irr", "finance_agent", "site_finance"),
    ],
)
def test_handoff_routes_to_the_right_specialist(
    client, auth_headers, cox, monkeypatch, question, agent, tool
):
    model = _handoff_model(_handoff_routes(cox))
    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": question}]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["handled_by"] == agent
    assert [c["tool"] for c in body["tools_called"]] == [tool]
    assert "not bankable" in body["answer"].lower()


def test_handoff_failed_tool_is_reported_not_invented(client, auth_headers, cox, monkeypatch):
    model = _handoff_model(_handoff_routes(cox))
    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": "what about an unknown site"}]},
        headers=auth_headers,
    )
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "TOOL_FAILURE"


def _text_response(msg: str):
    from agents import ModelResponse, Usage
    from openai.types.responses import ResponseOutputMessage, ResponseOutputText

    item = ResponseOutputMessage(
        id="m",
        role="assistant",
        status="completed",
        type="message",
        content=[ResponseOutputText(text=msg, type="output_text", annotations=[])],
    )
    return ModelResponse(output=[item], usage=Usage(), response_id=None)


def _first_specialist_text(inner, replacement: str):
    """Wraps a fake: the specialist's first final text is replaced (e.g. no disclaimer)."""
    from agents.models.interface import Model

    class Once(Model):
        replaced = 0

        async def get_response(self, system_instructions, *a, **k):
            out = await inner.get_response(system_instructions, *a, **k)
            is_text = out.output and getattr(out.output[0], "type", "") == "message"
            if is_text and "triage agent" not in system_instructions and not self.replaced:
                self.replaced += 1
                return _text_response(replacement)
            return out

        def stream_response(self, *a, **k):
            raise NotImplementedError

    return Once()


def test_handoff_missing_disclaimer_gets_one_corrective_retry(
    client, auth_headers, cox, monkeypatch
):
    model = _first_specialist_text(_handoff_model(_handoff_routes(cox)), "Result: fine.")
    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": "what is the yield of my site"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert model.replaced == 1 and "not bankable" in r.json()["answer"].lower()


def test_handoff_specialist_without_tools_is_rejected(client, auth_headers, cox, monkeypatch):
    from agents.models.interface import Model

    class NoTools(Model):
        async def get_response(
            self,
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            *a,
            **k,
        ):
            if "triage agent" in system_instructions:
                from agents import ModelResponse, Usage
                from openai.types.responses import ResponseFunctionToolCall

                item = ResponseFunctionToolCall(
                    id="f",
                    call_id="h-x",
                    name=next(h.tool_name for h in handoffs if "site_agent" in h.tool_name),
                    arguments="{}",
                    type="function_call",
                )
                return ModelResponse(output=[item], usage=Usage(), response_id=None)
            return _text_response(DEMO_DISCLAIMER)  # what gpt-oss did on Groq

        def stream_response(self, *a, **k):
            raise NotImplementedError

    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (NoTools(), "fake"))
    r = client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": "what is the yield of my site"}]},
        headers=auth_headers,
    )
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "AGENT_OUTPUT_INVALID"
    assert r.json()["error"]["details"] == {"check": "tools"}


def test_handoff_tracing_is_disabled(client, auth_headers, cox, monkeypatch):
    model = _handoff_model(_handoff_routes(cox))
    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (model, "fake"))
    client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": "what is the yield"}]},
        headers=auth_headers,
    )
    from agents.tracing import get_trace_provider

    assert get_trace_provider()._disabled is True


# --------------------------------------------------------------------------- smolagents


def _smol_model(*, final_text: str | None = None, climate: bool = False):
    from smolagents import Model
    from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction

    def tc(name: str, args: dict) -> ChatMessage:
        fn = ChatMessageToolCallFunction(name=name, arguments=args)
        return ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[ChatMessageToolCall(id=f"id-{name}", type="function", function=fn)],
        )

    class Fake(Model):
        def __init__(self):
            super().__init__(model_id="fake")
            self.step = 0

        def generate(
            self, messages, stop_sequences=None, response_format=None, tools_to_call_from=None, **kw
        ):
            self.step += 1
            seen = json.dumps([getattr(m, "content", None) for m in messages], default=str)
            if self.step == 1:
                return tc("simulate_anomalies", {"site": "Cox's Bazar", "scenario": "spike"})
            if climate and self.step == 2:
                return tc("lake_climatology", {"code": "no_such_site_code"})
            flagged = re.search(r'"flagged_count": (\d+)', seen)
            n = flagged.group(1) if flagged else "0"
            answer = final_text or (
                f"This data is simulated. The detector flagged {n} hours. {DEMO_DISCLAIMER}"
            )
            return tc("final_answer", {"answer": answer})

    return Fake()


def test_smolagents_explains_simulated_spike(client, auth_headers, cox, monkeypatch):
    monkeypatch.setattr(anomaly_agent, "build_model", lambda *_: (_smol_model(), "fake"))
    r = client.post(
        PATHS["explain"], json={"site_id": str(cox), "scenario": "spike"}, headers=auth_headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["simulated"] is True and body["disclaimer"] == DEMO_DISCLAIMER
    assert body["explanation"].lower().startswith("this data is simulated")
    lab = client.post(
        f"/api/v1/sites/{cox}/anomaly-lab", json={"scenario": "spike"}, headers=auth_headers
    ).json()
    assert body["flagged_hours"] == lab["flagged_hours"][:40]  # from the tool, not the model
    assert body["flagged_count"] == len(lab["flagged_hours"])


def test_smolagents_failed_climatology_is_a_warning(client, auth_headers, cox, monkeypatch):
    monkeypatch.setattr(
        anomaly_agent, "build_model", lambda *_: (_smol_model(climate=True), "fake")
    )
    r = client.post(PATHS["explain"], json={"site_id": str(cox)}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert any("lake_climatology failed" in w for w in r.json()["warnings"])


def test_smolagents_must_say_simulated_first(client, auth_headers, cox, monkeypatch):
    model = _smol_model(final_text=f"Turbine 3 has a fault. {DEMO_DISCLAIMER}")
    monkeypatch.setattr(anomaly_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(PATHS["explain"], json={"site_id": str(cox)}, headers=auth_headers)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "AGENT_OUTPUT_INVALID"


def test_smolagents_rejects_invented_numbers(client, auth_headers, cox, monkeypatch):
    model = _smol_model(
        final_text=f"This data is simulated. It flagged 777 hours. {DEMO_DISCLAIMER}"
    )
    monkeypatch.setattr(anomaly_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(PATHS["explain"], json={"site_id": str(cox)}, headers=auth_headers)
    assert r.status_code == 502


# ------------------------------------------------------------- optional libraries are optional


@pytest.mark.parametrize(
    ("module", "path", "body"),
    [
        ("pydantic_ai", "analyze", {"question": "x"}),
        ("agents", "handoff", {"messages": [{"role": "user", "content": "x"}]}),
        ("smolagents", "explain", None),
    ],
)
def test_missing_library_is_agents_unavailable(
    client, auth_headers, cox, monkeypatch, module, path, body
):
    monkeypatch.setenv("GROQ_API_KEY", "fake-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    for name in [m for m in sys.modules if m == module or m.startswith(module + ".")]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, module, None)
    try:
        r = client.post(PATHS[path], json=body or {"site_id": str(cox)}, headers=auth_headers)
    finally:
        get_settings.cache_clear()
    assert r.status_code == 503, r.text
    assert r.json()["error"]["code"] == "AGENTS_UNAVAILABLE"


def _design_routes():
    return {
        "best site": (
            "design_agent",
            {
                "tool": "create_best_site",
                "args": {"region": "bay_of_bengal", "turbine_class_id": ""},
            },
        ),
        "delete": (
            "design_agent",
            {"tool": "propose_delete_site", "args": {"site": "Cox's Bazar"}},
        ),
    }


def test_handoff_design_agent_creates_a_site_for_the_app(client, auth_headers, cox, monkeypatch):
    model = _handoff_model(_design_routes())
    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": "create the best site in the bay"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["handled_by"] == "design_agent"
    assert [c["tool"] for c in body["tools_called"]] == ["create_best_site"]
    assert "site_action" not in body["answer"]  # the model never saw the app payload
    (action,) = body["site_actions"]
    assert action["type"] == "site_created" and action["site"]["origin"] == "assistant"
    sites = client.get("/api/v1/sites", headers=auth_headers).json()
    assert action["site"]["id"] in {s["id"] for s in sites}


def test_handoff_design_agent_cannot_delete_a_user_site(client, auth_headers, cox, monkeypatch):
    model = _handoff_model(_design_routes())
    monkeypatch.setattr(handoff_agent, "build_model", lambda *_: (model, "fake"))
    r = client.post(
        PATHS["handoff"],
        json={"messages": [{"role": "user", "content": "delete cox's bazar"}]},
        headers=auth_headers,
    )
    # the only tool call failed (SITE_PROTECTED), so no answer is given
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "TOOL_FAILURE"
    assert client.get(f"/api/v1/sites/{cox}", headers=auth_headers).status_code == 200
