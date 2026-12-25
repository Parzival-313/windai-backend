"""The assistant's agent team: routing, per-agent tools, and progress frames (scripted models)."""

import json
from types import SimpleNamespace

import groq
import httpx
import pytest

from app.api.routers import chat as chat_router
from app.schemas.chat import ChatMessage
from app.services import chat_agents, chat_service
from app.services.chat_agents import AGENTS, Plan, parse_route, route_by_rules

STREAM_URL = "/api/v1/chat/stream"


def _text(text):
    delta = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _tool(name, arguments="{}"):
    call = SimpleNamespace(
        index=0, id="c1", function=SimpleNamespace(name=name, arguments=arguments)
    )
    delta = SimpleNamespace(content=None, tool_calls=[call])
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _rate_limited(retry_after=None):
    headers = {} if retry_after is None else {"retry-after": str(retry_after)}
    request = httpx.Request("POST", "https://groq.test")
    response = httpx.Response(429, headers=headers, request=request)
    return groq.APIStatusError("rate limit", response=response, body=None)


class FakeGroq:
    """`route` is the router's reply (text or an exception); `answers` are played in order."""

    def __init__(self, route, answers):
        self.route, self.answers, self.calls = route, list(answers), []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, *, stream=False, **kwargs):
        if not stream:
            if isinstance(self.route, Exception):
                raise self.route
            message = SimpleNamespace(content=self.route)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer

        async def chunks():
            for chunk in answer:
                yield chunk

        return chunks()


@pytest.fixture
def ask(client, auth_headers, monkeypatch):
    def run(fake, text="hello"):
        monkeypatch.setattr(chat_router, "_async_client", lambda: fake)
        body = {"messages": [{"role": "user", "content": text}]}
        r = client.post(STREAM_URL, json=body, headers=auth_headers)
        assert r.status_code == 200
        frames = [f.removeprefix("data: ") for f in r.text.strip().split("\n\n")]
        assert frames.pop() == "[DONE]"
        return [json.loads(f) for f in frames]

    return run


def test_every_agent_tool_exists_and_every_tool_has_an_agent_and_label():
    known = {t["function"]["name"] for t in chat_service.CHAT_TOOLS}
    used = {name for a in AGENTS.values() for name in a.tools}
    assert used <= known
    assert known - used <= {"get_yield"}  # get_yield_ml returns the physics yield too
    assert known <= set(chat_agents.TOOL_LABELS)


@pytest.mark.parametrize(
    ("raw", "ids"),
    [
        ('{"agents": ["finance"]}', ["finance"]),
        ('Sure: {"agents": ["design", "finance", "design"]}', ["design", "finance"]),
        ('{"agents": ["general", "site"]}', ["site"]),
        ('{"agents": ["site", "docs", "finance", "design"]}', ["site", "docs", "finance"]),
        ('{"agents": ["hacker"]}', None),
        ('{"agents": "site"}', None),
        ("not json", None),
        (None, None),
    ],
)
def test_parse_route(raw, ids):
    plan = parse_route(raw)
    assert (plan and [a.id for a in plan.agents]) == ids


@pytest.mark.parametrize(
    ("text", "agent"),
    [
        ("Create the best site for 60 MW", "design"),
        ("best site for a budget of 500 crore BDT?", "design"),
        ("choose the best coordinates", "design"),
        ("What is the LCOE of Teknaf?", "finance"),
        ("Rank all 10 Bangladesh sites", "analytics"),
        ("open the 3d view", "navigator"),
        ("How much can demand response cut the evening peak?", "grid"),
        ("When should rickshaws charge today?", "grid"),
        ("Why does Bangladesh have load shedding?", "grid"),
        ("How accurate is AEOLUS?", "docs"),
        ("list sites", "site"),
        ("hello", "general"),
    ],
)
def test_keyword_rules(text, agent):
    assert [a.id for a in route_by_rules(text).agents] == [agent]


def test_history_is_trimmed_but_the_question_is_kept():
    old = [ChatMessage(role="user", content="x" * 4000) for _ in range(5)]
    question = ChatMessage(role="user", content="q" * 8000)
    kept = chat_agents.recent_messages([*old, question])
    assert kept == [old[-1], question]


def test_stream_reports_the_plan_and_each_step(ask):
    fake = FakeGroq(
        '{"agents": ["analytics", "docs"]}', [[_tool("rank_bd_sites")], [_text("Kutubdia leads.")]]
    )
    events = ask(fake, "Rank the sites and explain the method")
    agent = [e for e in events if e["type"] == "agent"]
    assert [e["event"] for e in agent] == [
        "routing",
        "plan",
        "step_start",  # documentation search
        "step_end",
        "step_start",  # the ranking tool
        "step_end",
    ]
    assert [a["id"] for a in agent[1]["agents"]] == ["analytics", "docs"]
    assert agent[1]["routed_by"] == "ai"
    assert (agent[4]["agent"], agent[5]["ok"]) == ("analytics", True)
    assert events[-1] == {"type": "token", "text": "Kutubdia leads."}

    offered = {t["function"]["name"] for t in fake.calls[0]["tools"]}
    assert offered == set(AGENTS["analytics"].tools)


def test_router_failure_falls_back_to_rules(ask):
    events = ask(FakeGroq(_rate_limited(), [[_text("ok")]]), "What is the NPV?")
    plan = next(e for e in events if e.get("event") == "plan")
    assert plan["routed_by"] == "rules"
    assert [a["id"] for a in plan["agents"]] == ["finance"]


def test_short_rate_limit_is_waited_out(ask, monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(chat_service.asyncio, "sleep", sleep)
    n = len(chat_service.MODELS)
    fake = FakeGroq('{"agents": ["general"]}', [_rate_limited(3)] * n + [[_text("Hi!")]])
    events = ask(fake)
    assert {"type": "agent", "event": "waiting", "seconds": 4} in events
    assert events[-1] == {"type": "token", "text": "Hi!"}
    assert 3.5 in slept


@pytest.mark.parametrize("retry_after", [None, 600])
def test_long_or_unknown_rate_limit_fails_at_once(ask, retry_after):
    n = len(chat_service.MODELS)
    events = ask(FakeGroq('{"agents": ["general"]}', [_rate_limited(retry_after)] * n))
    assert events[-1] == {"type": "error", "text": chat_service.ALL_MODELS_FAILED_MESSAGE}


def test_two_agents_share_one_prompt_and_steps_go_to_the_owner():
    plan = Plan((AGENTS["design"], AGENTS["finance"]), "ai")
    prompt = chat_agents.system_prompt(plan)
    assert "## Design agent" in prompt and "## Finance agent" in prompt
    assert plan.owner_of("get_financials").id == "finance"
    assert plan.owner_of("create_best_site").id == "design"


@pytest.mark.parametrize(
    ("question", "routed", "design"),
    [
        ("compare building off Kutubdia with off Teknaf", "analytics", True),
        ("is there any place with 9 m/s wind?", "site", True),
        ("what is the yield of my Teknaf site?", "site", False),
        ("explain weibull at Teknaf", "docs", False),
    ],
)
def test_questions_about_places_always_reach_the_design_agent(question, routed, design):
    plan = chat_agents.Plan((chat_agents.AGENTS[routed],), "ai")
    ids = [a.id for a in chat_agents.include_design(plan, question).agents]
    assert ("design" in ids) is design and routed in ids


@pytest.mark.parametrize(
    ("question", "routed", "finance"),
    [
        ("Check this site: energy, economics and risk", "site", True),
        ("rank my sites by profit", "analytics", True),
        ("what is the yield of this site?", "site", False),
        ("what does LCOE mean?", "docs", False),
    ],
)
def test_money_questions_about_sites_always_reach_the_finance_agent(question, routed, finance):
    plan = chat_agents.Plan((chat_agents.AGENTS[routed],), "ai")
    ids = [a.id for a in chat_agents.include_finance(plan, question).agents]
    assert ("finance" in ids) is finance and routed in ids


def test_rules_send_a_place_or_a_plant_size_to_the_design_agent_in_any_language():
    assert route_by_rules("hatiya te valo jayga kothay").agents[0].id == "design"
    assert route_by_rules("ami 50 MW korte chai").agents[0].id == "design"
    assert route_by_rules("hello, how are you?").agents[0].id == "general"
