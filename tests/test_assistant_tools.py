"""Assistant tools: finance, forecast, dashboard control, and the `ui_action` stream frame."""

import json
from types import SimpleNamespace

import pytest

from app.api.routers import chat as chat_router
from app.services import assistant_tools, chat_service, forecast_service, site_service
from tests.test_chat_tools import (
    ScriptedAsyncCompletions,
    _parse_sse,
    _text_chunk,
    _tool_delta_chunk,
)


@pytest.fixture
def seeded(db, admin_user):
    return {s.name: s for s, _ in site_service.seed_bd_sites(db, admin_user)}


def run(db, user, name, args, default=None):
    return assistant_tools.execute(db, user, name, args, default_site_id=default)


def test_tools_are_offered_and_rules_in_prompt():
    names = [t["function"]["name"] for t in chat_service.CHAT_TOOLS]
    assert {"get_financials", "get_forecast", "dashboard_action"} <= set(names)
    assert "dashboard_action" in chat_service.SYSTEM_PROMPT
    assert "display only" in chat_service.SYSTEM_PROMPT


def test_financials_by_name_match_the_rest_endpoint(client, auth_headers, db, admin_user, seeded):
    sid = seeded["Cox's Bazar"].id
    out = run(db, admin_user, "get_financials", {"site": "Cox Bazar", "discount_rate": 0.08})
    rest = client.get(
        f"/api/v1/sites/{sid}/financials", params={"discount_rate": 0.08}, headers=auth_headers
    ).json()
    assert out["site_id"] == str(sid)
    assert out["physics"]["lcoe_bdt_per_mwh"] == rest["physics"]["lcoe_bdt_per_mwh"]
    assert out["assumptions"]["discount_rate"] == 0.08


def test_financials_reject_bad_assumptions(db, admin_user, seeded):
    out = run(db, admin_user, "get_financials", {"site": "Teknaf", "discount_rate": 5})
    assert out["error"] == "INVALID_ARGUMENTS"


def test_forecast_is_compact(db, admin_user, seeded, monkeypatch):
    def fake(db_, owner, sid, *, hours):
        point = SimpleNamespace(timestamp="2026-12-18T00:00", wind_speed_ms=7.0)
        low = SimpleNamespace(timestamp="2026-12-18T01:00", wind_speed_ms=5.0)
        return SimpleNamespace(
            forecast_source="open-meteo",
            forecast_hours=hours,
            wind_height_m=100,
            turbine_class_id="g36",
            n_turbines=16,
            series=[low, point],
            total_estimated_energy_kwh=123456.0,
            estimated_capacity_factor=0.3,
            stale=False,
            assumptions=["a"],
            disclaimer="demo",
        )

    monkeypatch.setattr(forecast_service, "get_site_forecast", fake)
    out = run(db, admin_user, "get_forecast", {"hours": 48}, default=seeded["Teknaf"].id)
    assert out["hours"] == 48 and out["mean_wind_speed_ms"] == 6.0
    assert out["max_wind_at"] == "2026-12-18T00:00" and out["total_estimated_energy_mwh"] == 123.5
    assert run(db, admin_user, "get_forecast", {"hours": 5})["error"] == "INVALID_ARGUMENTS"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"action": "show_view", "view": "wind_map"}, {"view": "wind_map"}),
        ({"action": "open_panel", "panel": "finance"}, {"panel": "finance"}),
        ({"action": "set_basemap", "basemap": "dark"}, {"basemap": "dark"}),
        ({"action": "fly_to", "lat": 21.4, "lon": 91.9, "zoom": 9}, {"lat": 21.4, "zoom": 9.0}),
        ({"action": "set_terrain", "on": True}, {"on": True}),
        ({"action": "set_theme", "theme": "light"}, {"theme": "light"}),
        ({"action": "show_region"}, {}),
    ],
)
def test_dashboard_actions(db, admin_user, args, expected):
    out = run(db, admin_user, "dashboard_action", args)
    model_view, events = assistant_tools.app_events(out)
    assert "ui_action" not in model_view
    ((kind, ui),) = events
    assert kind == "ui_action" and ui["action"] == args["action"]
    for key, value in expected.items():
        assert ui[key] == value


@pytest.mark.parametrize(
    "args",
    [
        {"action": "explode"},
        {"action": "show_view", "view": "4d"},
        {"action": "fly_to", "lat": 200, "lon": 0},
        {"action": "set_orbit", "on": "yes"},
        {"action": "select_site"},
    ],
)
def test_dashboard_rejects_bad_arguments(db, admin_user, args):
    out = run(db, admin_user, "dashboard_action", args)
    assert out["error"] == "INVALID_ARGUMENTS" and "ui_action" not in out


def test_select_site_resolves_names_and_hides_other_users_sites(db, admin_user, seeded):
    out = run(db, admin_user, "dashboard_action", {"action": "select_site", "site": "hatiya"})
    assert out.get("error") == "SITE_NOT_FOUND" or out["applied"]["site_name"] == "Hatiya Island"
    out = run(
        db, admin_user, "dashboard_action", {"action": "select_site", "site": "Hatiya Island"}
    )
    assert out["applied"]["site_id"] == str(seeded["Hatiya Island"].id)
    out = run(
        db,
        admin_user,
        "dashboard_action",
        {"action": "select_site", "site": "00000000-0000-0000-0000-000000000000"},
    )
    assert out["error"] == "SITE_NOT_FOUND"


def test_dashboard_state_reaches_the_model(client, auth_headers, monkeypatch):
    def handler(call_idx, call):
        assert "Dashboard now: view=wind_map, panel=finance." in call["messages"][0]["content"]
        return [_text_chunk("ok")]

    completions = ScriptedAsyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )
    r = client.post(
        "/api/v1/chat/stream",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "dashboard": {"view": "wind_map", "panel": "finance"},
        },
        headers=auth_headers,
    )
    assert r.status_code == 200 and completions.calls


def test_stream_emits_ui_action(client, auth_headers, monkeypatch):
    def handler(call_idx, call):
        if call_idx == 0:
            return [
                _tool_delta_chunk(
                    index=0,
                    call_id="c1",
                    name="dashboard_action",
                    arguments='{"action": "show_view", "view": "3d"}',
                )
            ]
        tool_msg = next(m for m in call["messages"] if m["role"] == "tool")
        assert "ui_action" not in tool_msg["content"]
        assert json.loads(tool_msg["content"])["status"] == "done_in_app"
        return [_text_chunk("Switched to 3D.")]

    completions = ScriptedAsyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )
    r = client.post(
        "/api/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "switch to 3d"}]},
        headers=auth_headers,
    )
    events = _parse_sse(r.text)
    assert {"type": "ui_action", "action": {"action": "show_view", "view": "3d"}} in events
    assert {"type": "token", "text": "Switched to 3D."} in events


def test_request_too_large_for_one_model_tries_the_next():
    """Groq 413 = over THIS model's tokens-per-minute limit; another model has its own."""
    from tests.test_chat_tools import _status_error

    assert chat_service.is_retryable_model_error(_status_error(413))
    assert not chat_service.is_retryable_model_error(_status_error(401))


def test_malformed_tool_call_mid_answer_continues_on_the_next_model(
    client, auth_headers, monkeypatch
):
    """Live run 2026-12-18: qwen streamed text, then Groq ended the stream with "tool call
    validation failed: attempted to call tool 'propose humanity'". The next model finishes."""
    import groq
    import httpx

    bad = groq.APIError(
        "tool call validation failed: attempted to call tool 'propose humanity' which was not "
        "in request.tools",
        httpx.Request("POST", "https://groq.test"),
        body=None,
    )

    class Stream:
        def __init__(self, items):
            self.items = items

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for item in self.items:
                if isinstance(item, Exception):
                    raise item
                yield item

        async def close(self):
            pass

    calls = []

    async def create(*, model, messages, stream, **kwargs):
        calls.append(model)
        if len(calls) == 1:
            return Stream([_text_chunk("Let me check. "), bad])
        return Stream([_text_chunk("Done.")])

    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    r = client.post(
        "/api/v1/chat/stream",
        json={"messages": [{"role": "user", "content": "LCOE of Teknaf?"}]},
        headers=auth_headers,
    )
    events = _parse_sse(r.text)
    tokens = "".join(e["text"] for e in events if isinstance(e, dict) and e["type"] == "token")
    assert tokens == "Let me check. \n\nDone."
    assert not [e for e in events if isinstance(e, dict) and e["type"] == "error"]
    assert calls[0] != calls[1]
