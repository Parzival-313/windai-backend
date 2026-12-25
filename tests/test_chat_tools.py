"""P5 tests: site-aware chat tool calling, owner scoping, 4-round cap, and fallback."""

import copy
import json
import uuid
from types import SimpleNamespace

import groq
import httpx

from app.api.routers import chat as chat_router
from app.models.user import User
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import assistant_tools, chat_service, design_tools, site_service

CHAT_URL = "/api/v1/chat"
STREAM_URL = "/api/v1/chat/stream"


def _status_error(status: int) -> groq.APIStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://groq.test"))
    return groq.APIStatusError("fake error", response=response, body=None)


def _text_chunk(text: str | None, *, reasoning: str | None = None):
    delta = SimpleNamespace(content=text, reasoning=reasoning, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], x_groq=None)


def _tool_delta_chunk(
    *,
    index: int = 0,
    call_id: str | None = None,
    name: str | None = None,
    arguments: str | None = None,
    reasoning: str | None = None,
):
    fn = SimpleNamespace(name=name, arguments=arguments)
    tc = SimpleNamespace(index=index, id=call_id, type="function", function=fn)
    delta = SimpleNamespace(content=None, reasoning=reasoning, tool_calls=[tc])
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], x_groq=None)


def _parse_sse(raw: str) -> list[dict | str]:
    assert raw.endswith("\n\n")
    events: list[dict | str] = []
    for frame in raw.strip("\n").split("\n\n"):
        assert frame.startswith("data: ")
        payload = frame.removeprefix("data: ")
        event = payload if payload == "[DONE]" else json.loads(payload)
        # progress frames (type "agent") have their own tests in test_chat_agents.py
        if event == "[DONE]" or event["type"] != "agent":
            events.append(event)
    return events


class ScriptedSyncCompletions:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def create(self, *, model, messages, stream, **kwargs):
        call_snapshot = {
            "model": model,
            "messages": copy.deepcopy(messages),
            "stream": stream,
            **copy.deepcopy(kwargs),
        }
        self.calls.append(call_snapshot)
        return iter(self._handler(len(self.calls) - 1, call_snapshot))


class ScriptedAsyncStream:
    def __init__(self, chunks: list):
        self._chunks = list(chunks)
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk

    async def close(self):
        self.closed = True


class ScriptedAsyncCompletions:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []
        self.streams: list[ScriptedAsyncStream] = []

    async def create(self, *, model, messages, stream, **kwargs):
        call_snapshot = {
            "model": model,
            "messages": copy.deepcopy(messages),
            "stream": stream,
            **copy.deepcopy(kwargs),
        }
        self.calls.append(call_snapshot)
        chunks = self._handler(len(self.calls) - 1, call_snapshot)
        fake_stream = ScriptedAsyncStream(chunks)
        self.streams.append(fake_stream)
        return fake_stream


# --- Tool definitions & prompt rules --------------------------------------------------


def test_tool_definitions_match_p5_spec():
    names = [t["function"]["name"] for t in chat_service.CHAT_TOOLS]
    assert names[:7] == [
        "list_sites",
        "get_resource",
        "get_yield",
        "get_yield_ml",
        "list_turbine_classes",
        "rank_bd_sites",
        "simulate_what_if",
    ]
    # then the site-design tools (tests/test_site_design.py) and the finance / forecast /
    # dashboard tools (tests/test_assistant_tools.py)
    assert names[7:] == [t["function"]["name"] for t in design_tools.TOOLS + assistant_tools.TOOLS]
    for tool in chat_service.CHAT_TOOLS[:7]:
        assert tool["type"] == "function"
        params = tool["function"]["parameters"]
        assert params["type"] == "object"
        tool_name = tool["function"]["name"]
        if tool_name in {"get_resource", "get_yield", "get_yield_ml"}:
            assert params["required"] == ["site_id"]
            assert params["properties"]["site_id"]["type"] == "string"
        elif tool_name == "simulate_what_if":
            assert params["required"] == ["site_id", "count"]
            assert params["properties"]["site_id"]["type"] == "string"
            assert params["properties"]["count"]["type"] == "integer"
        else:
            assert params["required"] == []


def test_system_prompt_enforces_yield_and_ml_caveats():
    prompt = chat_service.SYSTEM_PROMPT.lower()
    assert "physics" in prompt and "lower" in prompt and "conservative" in prompt
    assert "upper-range scenario" in prompt
    assert "30-site us demo dataset" in prompt
    assert DEMO_DISCLAIMER in prompt
    assert "never bankable" in prompt
    assert "extrapolating" in prompt


# --- Direct execute_tool tests --------------------------------------------------------


def test_execute_tool_owner_scoping_and_results(db, admin_user):
    other = User(email="other-chat@example.com", password_hash="x")
    db.add(other)
    db.commit()

    cox = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Cox's Bazar", lat=21.45, lon=91.98, radius=3000, count=30, model="g36"),
    )
    siraj = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Sirajganj", lat=24.45, lon=89.70, radius=3000, count=20, model="g36"),
    )
    theirs = site_service.create_site(
        db,
        other,
        SiteCreate(name="Other User Site", lat=22.0, lon=91.5, radius=3000, count=10, model="g36"),
    )

    listed = chat_service.execute_tool(db, admin_user, "list_sites", "{}")
    assert listed["count"] == 2
    listed_ids = {s["site_id"] for s in listed["sites"]}
    assert listed_ids == {str(cox.id), str(siraj.id)}
    assert str(theirs.id) not in listed_ids

    res_cox = chat_service.execute_tool(db, admin_user, "get_resource", {"site_id": str(cox.id)})
    assert res_cox["matched_reference"]["code"] == "cox_bazar"
    assert res_cox["disclaimer"] == DEMO_DISCLAIMER

    yield_cox = chat_service.execute_tool(
        db, admin_user, "get_yield", json.dumps({"site_id": str(cox.id)})
    )
    assert yield_cox["physics_aep_mwh"] > 0
    assert yield_cox["disclaimer"] == DEMO_DISCLAIMER

    ml_cox = chat_service.execute_tool(
        db, admin_user, "get_yield_ml", json.dumps({"site_id": str(cox.id)})
    )
    assert ml_cox["extrapolating"] is False
    assert ml_cox["corrected_cf"] > ml_cox["physics_cf"]
    assert ml_cox["disclaimer"] == DEMO_DISCLAIMER

    ml_siraj = chat_service.execute_tool(
        db, admin_user, "get_yield_ml", json.dumps({"site_id": str(siraj.id)})
    )
    assert ml_siraj["extrapolating"] is True
    assert ml_siraj["disclaimer"] == DEMO_DISCLAIMER

    # Owner scoping blocks access to another user's site_id.
    for tool_name in ("get_resource", "get_yield", "get_yield_ml"):
        denied = chat_service.execute_tool(
            db, admin_user, tool_name, json.dumps({"site_id": str(theirs.id)})
        )
        assert denied["error"] == "SITE_NOT_FOUND"

    # default_site_id fallback works when site_id is omitted.
    fallback_res = chat_service.execute_tool(
        db, admin_user, "get_resource", "{}", default_site_id=cox.id
    )
    assert fallback_res["site_id"] == str(cox.id)

    # Turbine classes list returns seeded classes.
    classes = chat_service.execute_tool(db, admin_user, "list_turbine_classes", "{}")
    assert classes["count"] >= 3
    assert {"g36", "g45", "g62"}.issubset({c["id"] for c in classes["turbine_classes"]})


def test_execute_tool_error_handling(db, admin_user):
    assert chat_service.execute_tool(db, admin_user, "list_sites", "{bad-json")["error"] == (
        "INVALID_ARGUMENTS"
    )
    assert chat_service.execute_tool(db, admin_user, "get_yield", "{}")["error"] == (
        "MISSING_SITE_ID"
    )
    assert (
        chat_service.execute_tool(
            db, admin_user, "get_yield", json.dumps({"site_id": "not-a-uuid"})
        )["error"]
        == "INVALID_SITE_ID"
    )
    assert chat_service.execute_tool(db, admin_user, "does_not_exist", "{}")["error"] == (
        "UNKNOWN_TOOL"
    )


# --- Endpoint tests: sync /api/v1/chat ------------------------------------------------


def test_sync_chat_multi_round_fragmented_tool_calls(
    client, db, admin_user, auth_headers, monkeypatch
):
    cox = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Cox's Bazar", lat=21.45, lon=91.98, radius=3000, count=30, model="g36"),
    )

    def handler(call_idx, call):
        if call_idx == 0:
            return [
                _tool_delta_chunk(index=0, call_id="call_list", name="list_sites", arguments="{}"),
            ]
        if call_idx == 1:
            # Verify tool result was fed back into messages.
            tool_msgs = [m for m in call["messages"] if m["role"] == "tool"]
            assert len(tool_msgs) == 1
            payload = json.loads(tool_msgs[0]["content"])
            assert payload["count"] == 1
            assert payload["sites"][0]["site_id"] == str(cox.id)

            # Stream fragmented arguments across multiple chunks.
            arg_json = json.dumps({"site_id": str(cox.id)})
            mid = len(arg_json) // 2
            return [
                _tool_delta_chunk(
                    index=0, call_id="call_ml", name="get_yield_ml", arguments=arg_json[:mid]
                ),
                _tool_delta_chunk(index=0, arguments=arg_json[mid:]),
            ]
        tool_msgs = [m for m in call["messages"] if m["role"] == "tool"]
        assert len(tool_msgs) == 2
        ml_payload = json.loads(tool_msgs[1]["content"])
        assert ml_payload["disclaimer"] == DEMO_DISCLAIMER
        return [_text_chunk("Physics is conservative; "), _text_chunk("ML is upper scenario.")]

    completions = ScriptedSyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    r = client.post(
        CHAT_URL,
        json={"messages": [{"role": "user", "content": "Analyze my site yield"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    assert r.text == "Physics is conservative; ML is upper scenario."
    assert len(completions.calls) == 3
    assert completions.calls[0]["tools"] == chat_service.CHAT_TOOLS


def test_sync_chat_enforces_four_round_cap(client, db, admin_user, auth_headers, monkeypatch):
    def handler(call_idx, call):
        if call_idx < chat_service.MAX_TOOL_ROUNDS:
            assert "tools" in call
            return [
                _tool_delta_chunk(
                    index=0,
                    call_id=f"call_{call_idx}",
                    name="list_turbine_classes",
                    arguments="{}",
                )
            ]
        # 5th call (after 4 tool rounds) must omit tools to force a final reply.
        assert "tools" not in call
        assert "tool_choice" not in call
        return [_text_chunk("Final answer after 4 tool rounds.")]

    completions = ScriptedSyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    r = client.post(
        CHAT_URL,
        json={"messages": [{"role": "user", "content": "Keep checking"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    assert r.text == "Final answer after 4 tool rounds."
    assert len(completions.calls) == chat_service.MAX_TOOL_ROUNDS + 1


# --- Endpoint tests: async SSE /api/v1/chat/stream ------------------------------------


def test_stream_chat_site_id_context_and_default_tool_arg(
    client, db, admin_user, auth_headers, monkeypatch
):
    siraj = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Sirajganj", lat=24.45, lon=89.70, radius=3000, count=20, model="g36"),
    )

    def handler(call_idx, call):
        if call_idx == 0:
            sys_msg = call["messages"][0]["content"]
            assert str(siraj.id) in sys_msg
            assert "Sirajganj" in sys_msg
            return [
                _text_chunk(None, reasoning="Checking active site ML yield"),
                _tool_delta_chunk(
                    index=0, call_id="call_siraj", name="get_yield_ml", arguments="{}"
                ),
            ]
        tool_msg = next(m for m in call["messages"] if m["role"] == "tool")
        ml_data = json.loads(tool_msg["content"])
        assert ml_data["site_id"] == str(siraj.id)
        assert ml_data["extrapolating"] is True
        assert ml_data["disclaimer"] == DEMO_DISCLAIMER
        return [_text_chunk("Sirajganj is extrapolating; demo screening data, not bankable.")]

    completions = ScriptedAsyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    r = client.post(
        STREAM_URL,
        json={
            "site_id": str(siraj.id),
            "messages": [{"role": "user", "content": "How does this site look?"}],
        },
        headers=auth_headers,
    )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events == [
        {"type": "thinking", "text": "Checking active site ML yield"},
        {"type": "token", "text": "Sirajganj is extrapolating; demo screening data, not bankable."},
        "[DONE]",
    ]
    assert all(s.closed for s in completions.streams)


def test_stream_chat_rejects_foreign_or_missing_site_id_before_groq(
    client, db, auth_headers, monkeypatch
):
    other = User(email="other-stream@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(
        db,
        other,
        SiteCreate(name="Hidden", lat=21.45, lon=91.98, radius=3000, count=10, model="g36"),
    )

    called = False

    async def fail_if_called(**_kwargs):
        nonlocal called
        called = True
        raise AssertionError("Groq should not be called for invalid site_id")

    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=fail_if_called))
        ),
    )

    for bad_id in (str(theirs.id), str(uuid.uuid4())):
        r = client.post(
            STREAM_URL,
            json={"site_id": bad_id, "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "SITE_NOT_FOUND"
    assert called is False


def test_stream_chat_owner_scoping_inside_tool_call(client, db, auth_headers, monkeypatch):
    other = User(email="other-tool@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(
        db,
        other,
        SiteCreate(name="Secret Farm", lat=21.45, lon=91.98, radius=3000, count=10, model="g36"),
    )

    def handler(call_idx, call):
        if call_idx == 0:
            return [
                _tool_delta_chunk(
                    index=0,
                    call_id="call_steal",
                    name="get_yield_ml",
                    arguments=json.dumps({"site_id": str(theirs.id)}),
                )
            ]
        tool_msg = next(m for m in call["messages"] if m["role"] == "tool")
        err_payload = json.loads(tool_msg["content"])
        assert err_payload["error"] == "SITE_NOT_FOUND"
        assert "Secret Farm" not in tool_msg["content"]
        return [_text_chunk("I could not find that site.")]

    completions = ScriptedAsyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    r = client.post(
        STREAM_URL,
        json={"messages": [{"role": "user", "content": "Show that other site"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    assert _parse_sse(r.text) == [
        {"type": "token", "text": "I could not find that site."},
        "[DONE]",
    ]


def test_stream_chat_enforces_four_round_cap_and_mid_loop_fallback(
    client, db, admin_user, auth_headers, monkeypatch
):
    calls: list[dict] = []
    streams: list[ScriptedAsyncStream] = []

    async def create(*, model, messages, stream, **kwargs):
        calls.append({"model": model, "messages": copy.deepcopy(messages), **kwargs})
        # On round 1, preferred model fails with 429; fall back without reasoning params.
        if len(calls) == 2 and model == chat_service.MODELS[0]:
            raise _status_error(429)

        tool_rounds_so_far = sum(1 for m in messages if m["role"] == "tool")
        if tool_rounds_so_far < chat_service.MAX_TOOL_ROUNDS:
            assert "tools" in kwargs
            s = ScriptedAsyncStream(
                [
                    _tool_delta_chunk(
                        index=0,
                        call_id=f"call_r{tool_rounds_so_far}",
                        name="list_sites",
                        arguments="{}",
                    )
                ]
            )
        else:
            assert "tools" not in kwargs
            s = ScriptedAsyncStream([_text_chunk("Done after 4 rounds via fallback.")])
        streams.append(s)
        return s

    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )

    r = client.post(
        STREAM_URL,
        json={"messages": [{"role": "user", "content": "Check my sites 4 times"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events == [
        {"type": "token", "text": "Done after 4 rounds via fallback."},
        "[DONE]",
    ]
    assert all(
        event == "[DONE]" or event["type"] in {"thinking", "token", "error"} for event in events
    )
    assert [c["model"] for c in calls] == [
        chat_service.MODELS[0],  # round 0
        chat_service.MODELS[0],  # round 1 fails 429
        chat_service.MODELS[1],  # round 1 fallback succeeds
        chat_service.MODELS[1],  # round 2
        chat_service.MODELS[1],  # round 3
        chat_service.MODELS[1],  # round 4 (no tools)
    ]
    assert "reasoning_effort" not in calls[2]
    assert all(s.closed for s in streams)


# --- P8 stretch chat tools: rank_bd_sites & simulate_what_if --------------------------


def test_execute_tool_p8_rank_bd_sites_and_simulate_what_if(db, admin_user):
    other = User(email="other-p8-tool@example.com", password_hash="x")
    db.add(other)
    db.commit()

    cox = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Cox's Bazar", lat=21.45, lon=91.98, radius=3000, count=10, model="g36"),
    )
    theirs = site_service.create_site(
        db,
        other,
        SiteCreate(name="Foreign Site", lat=22.0, lon=91.5, radius=3000, count=10, model="g36"),
    )

    ranked_default = chat_service.execute_tool(db, admin_user, "rank_bd_sites", "{}")
    assert ranked_default["count"] == 10
    assert ranked_default["sort_by"] == "physics_cf"
    assert ranked_default["turbine_class_id"] == "g36"
    assert ranked_default["sites"][0]["code"] == "hatiya_island"
    assert ranked_default["sites"][-1]["code"] == "sirajganj"
    assert ranked_default["sites"][-1]["extrapolating"] is True
    assert ranked_default["disclaimer"] == DEMO_DISCLAIMER

    ranked_ws = chat_service.execute_tool(
        db,
        admin_user,
        "rank_bd_sites",
        {"sort_by": "mean_ws_ms", "turbine_class_id": "g45"},
    )
    assert ranked_ws["sort_by"] == "mean_ws_ms"
    assert ranked_ws["turbine_class_id"] == "g45"
    ws_vals = [s["mean_ws_ms"] for s in ranked_ws["sites"]]
    assert ws_vals == sorted(ws_vals, reverse=True)

    assert (
        chat_service.execute_tool(db, admin_user, "rank_bd_sites", {"sort_by": "bad"})["error"]
        == "INVALID_ARGUMENTS"
    )
    assert (
        chat_service.execute_tool(
            db, admin_user, "rank_bd_sites", {"turbine_class_id": "missing_cls"}
        )["error"]
        == "TURBINE_CLASS_NOT_FOUND"
    )

    sim = chat_service.execute_tool(
        db,
        admin_user,
        "simulate_what_if",
        {"count": 25, "turbine_class_id": "g62"},
        default_site_id=cox.id,
    )
    assert sim["site_id"] == str(cox.id)
    assert sim["baseline"]["n_turbines"] == 10
    assert sim["baseline"]["turbine_class_id"] == "g36"
    assert sim["scenario"]["n_turbines"] == 25
    assert sim["scenario"]["turbine_class_id"] == "g62"
    assert sim["disclaimer"] == DEMO_DISCLAIMER

    # Saved site must remain untouched.
    persisted = site_service.get_site(db, admin_user, cox.id)
    assert persisted.turbine_count == 10
    assert persisted.turbine_class_id == "g36"
    assert len(persisted.turbines) == 10

    # Owner scoping & argument checks on simulate_what_if.
    assert (
        chat_service.execute_tool(
            db, admin_user, "simulate_what_if", {"site_id": str(theirs.id), "count": 20}
        )["error"]
        == "SITE_NOT_FOUND"
    )
    for bad_args in (
        {"site_id": str(cox.id)},
        {"site_id": str(cox.id), "count": True},
        {"site_id": str(cox.id), "count": "20"},
    ):
        assert (
            chat_service.execute_tool(db, admin_user, "simulate_what_if", bad_args)["error"]
            == "INVALID_ARGUMENTS"
        )
    assert (
        chat_service.execute_tool(
            db, admin_user, "simulate_what_if", {"site_id": str(cox.id), "count": 999}
        )["error"]
        == "VALIDATION_ERROR"
    )


def test_sync_chat_invokes_p8_rank_and_what_if_tools(
    client, db, admin_user, auth_headers, monkeypatch
):
    cox = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Cox's Bazar", lat=21.45, lon=91.98, radius=3000, count=10, model="g36"),
    )

    def handler(call_idx, call):
        if call_idx == 0:
            return [
                _tool_delta_chunk(
                    index=0,
                    call_id="call_rank",
                    name="rank_bd_sites",
                    arguments=json.dumps({"sort_by": "physics_cf"}),
                )
            ]
        if call_idx == 1:
            return [
                _tool_delta_chunk(
                    index=0,
                    call_id="call_whatif",
                    name="simulate_what_if",
                    arguments=json.dumps({"count": 20}),
                )
            ]
        tool_msgs = [m for m in call["messages"] if m["role"] == "tool"]
        assert len(tool_msgs) == 2
        rank_res = json.loads(tool_msgs[0]["content"])
        whatif_res = json.loads(tool_msgs[1]["content"])
        assert rank_res["sites"][0]["code"] == "hatiya_island"
        assert whatif_res["scenario"]["n_turbines"] == 20
        assert whatif_res["disclaimer"] == DEMO_DISCLAIMER
        return [
            _text_chunk(
                "Hatiya Island ranks #1; 20 turbines doubles physics and ML screening AEP "
                "(demo screening data, not bankable)."
            )
        ]

    completions = ScriptedSyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )

    r = client.post(
        CHAT_URL,
        json={
            "site_id": str(cox.id),
            "messages": [{"role": "user", "content": "Rank BD sites and test 20 turbines here."}],
        },
        headers=auth_headers,
    )
    assert r.status_code == 200
    assert "Hatiya Island" in r.text
    assert len(completions.calls) == 3


def test_stream_chat_404_fallback_never_retries_dead_model_and_keeps_tool_loop(
    client, db, admin_user, auth_headers, monkeypatch
):
    cox = site_service.create_site(
        db,
        admin_user,
        SiteCreate(name="Cox's Bazar", lat=21.45, lon=91.98, radius=3000, count=10, model="g36"),
    )
    calls: list[dict] = []

    async def create(*, model, messages, stream, **kwargs):
        calls.append({"model": model, "messages": copy.deepcopy(messages), **kwargs})
        # Round 0: model 0 streams thinking + tool call; round 1: model 0 gets 429,
        # model 1 gets 404 (retired), model 2 finishes remaining tool rounds and answers.
        if len(calls) == 2 and model == chat_service.MODELS[0]:
            raise _status_error(429)
        if model == chat_service.MODELS[1]:
            raise _status_error(404)

        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if len(tool_msgs) == 0:
            return ScriptedAsyncStream(
                [
                    _tool_delta_chunk(
                        index=0,
                        call_id="call_res",
                        name="get_resource",
                        arguments=json.dumps({"site_id": str(cox.id)}),
                        reasoning="Looking up wind resource",
                    )
                ]
            )
        if len(tool_msgs) == 1:
            return ScriptedAsyncStream(
                [
                    _tool_delta_chunk(
                        index=0,
                        call_id="call_ml",
                        name="get_yield_ml",
                        arguments=json.dumps({"site_id": str(cox.id)}),
                    )
                ]
            )
        return ScriptedAsyncStream([_text_chunk("Cox's Bazar mean wind is 4.31 m/s.")])

    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )

    r = client.post(
        STREAM_URL,
        json={
            "site_id": str(cox.id),
            "messages": [{"role": "user", "content": "Give resource and ML yield"}],
        },
        headers=auth_headers,
    )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events == [
        {"type": "thinking", "text": "Looking up wind resource"},
        {"type": "token", "text": "Cox's Bazar mean wind is 4.31 m/s."},
        "[DONE]",
    ]
    assert [c["model"] for c in calls] == [
        chat_service.MODELS[0],  # round 0
        chat_service.MODELS[0],  # round 1 -> 429
        chat_service.MODELS[1],  # round 1 -> 404
        chat_service.MODELS[2],  # round 1 -> tool_call 2
        chat_service.MODELS[2],  # round 2 -> final answer (dead models never retried)
    ]


def test_stream_chat_all_models_fail_mid_loop_emits_friendly_sse_error(
    client, db, admin_user, auth_headers, monkeypatch
):
    calls: list[str] = []

    async def create(*, model, messages, stream, **kwargs):
        calls.append(model)
        if len(calls) == 1:
            return ScriptedAsyncStream(
                [_tool_delta_chunk(index=0, call_id="c1", name="list_sites", arguments="{}")]
            )
        raise _status_error(404)

    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )

    r = client.post(
        STREAM_URL,
        json={"messages": [{"role": "user", "content": "list sites"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events[-1] == "[DONE]"
    assert events[0]["type"] == "error"
    assert "unavailable" in events[0]["text"].lower()
    assert calls == [
        chat_service.MODELS[0],
        chat_service.MODELS[0],
        chat_service.MODELS[1],
        chat_service.MODELS[2],
    ]
