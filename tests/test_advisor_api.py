"""PB1–PB3 tests: POST /api/v1/advisor with mocked Groq completions."""

import copy
import json
import uuid
from types import SimpleNamespace

import groq
import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routers import advisor as advisor_router
from app.main import create_app
from app.schemas.advisor import ASSUMPTION_LABEL, AdvisorOut, FinancialAssumptionsOverride
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import (
    advisor_service,
    chat_service,
    financial_service,
    ml_service,
    ranking_service,
    site_service,
)

URL = "/api/v1/advisor"


def _status_error(
    status: int, *, body: dict | None = None, message: str = "fake error"
) -> groq.APIStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://groq.test"))
    return groq.APIStatusError(message, response=response, body=body)


def _timeout_error() -> groq.APITimeoutError:
    return groq.APITimeoutError(request=httpx.Request("POST", "https://groq.test"))


def _completion_response(content: str | None):
    msg = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeAdvisorCompletions:
    def __init__(
        self,
        *,
        fail: dict[str, Exception] | None = None,
        replies: list[str | None] | None = None,
        default_text: str = "Technical screening summary (demo screening data, not bankable).",
    ):
        self.fail = fail or {}
        self._replies = list(replies) if replies is not None else []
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
        content = self._replies.pop(0) if self._replies else self.default_text
        return _completion_response(content)


@pytest.fixture
def fake_groq(monkeypatch):
    def install(
        *,
        fail: dict[str, Exception] | None = None,
        replies: list[str | None] | None = None,
        default_text: str = "Technical screening summary (demo screening data, not bankable).",
    ) -> FakeAdvisorCompletions:
        completions = FakeAdvisorCompletions(
            fail=fail,
            replies=replies,
            default_text=default_text,
        )
        fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        monkeypatch.setattr(advisor_router, "_client", lambda: fake)
        return completions

    return install


@pytest.fixture
def bd_sites(db, admin_user):
    seeded = site_service.seed_bd_sites(db, admin_user)
    return {site.name: site for site, _ in seeded}


def test_advisor_requires_auth(client, db):
    r = client.post(URL, json={"question": "Compare Cox's Bazar and Teknaf."})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_advisor_without_groq_key_is_503(client, auth_headers):
    advisor_router._client.cache_clear()
    r = client.post(
        URL,
        json={"question": "Summarize Cox's Bazar."},
        headers=auth_headers,
    )
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_advisor_supplied_single_site_skips_understand_and_no_comparison(
    client, auth_headers, bd_sites, fake_groq, monkeypatch
):
    rank_calls: list[tuple] = []
    real_rank = ranking_service.rank_bangladesh_sites

    def spy_rank(*args, **kwargs):
        rank_calls.append((args, kwargs))
        return real_rank(*args, **kwargs)

    monkeypatch.setattr(ranking_service, "rank_bangladesh_sites", spy_rank)
    completions = fake_groq()

    cox = bd_sites["Cox's Bazar"]
    r = client.post(
        URL,
        json={
            "question": "What are the physics and ML numbers for Cox's Bazar?",
            "site_ids": [str(cox.id)],
            "language": "en",
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert len(completions.calls) == 1
    assert rank_calls == []
    assert body["language"] == "en"
    assert body["disclaimer"] == DEMO_DISCLAIMER
    assert body["report"]["language"] == "en"
    assert body["report"]["disclaimer"] == DEMO_DISCLAIMER
    assert len(body["report"]["sections"]) >= 1

    assert len(body["sites"]) == 1
    site_block = body["sites"][0]
    assert site_block["site_id"] == str(cox.id)
    assert site_block["name"] == "Cox's Bazar"
    assert site_block["extrapolating"] is False
    assert set(site_block["technical"]) == {"resource", "physics", "ml"}
    assert site_block["technical"]["physics"]["aep_mwh"] > 0
    assert site_block["technical"]["ml"]["aep_mwh"] > 0
    assert site_block["technical"]["ml"]["correction_factor"] > 1.0

    fin = site_block["financial"]
    assert fin is not None
    assert fin["currency"] == "BDT"
    assert fin["capacity_mw"] > 0
    assert fin["assumption_label"] == ASSUMPTION_LABEL
    assert fin["disclaimer"] == DEMO_DISCLAIMER
    assert fin["physics"]["lcoe_bdt_per_mwh"] > 0
    assert fin["ml"]["lcoe_bdt_per_mwh"] > 0
    assert isinstance(fin["physics"]["npv_bdt"], float)
    assert isinstance(fin["ml"]["npv_bdt"], float)
    assert fin["assumptions"]["project_life_years"] == 20
    assert "app/data/financial_assumptions.json" in body["sources"]

    assert len(body["ranking"]) == 1
    row = body["ranking"][0]
    assert row["rank"] == 1
    assert row["total"] == 1
    assert row["sort_metric"] == "physics_cf"
    assert row["note"] == "single site, no comparison"
    assert row["physics_aep_mwh"] == site_block["technical"]["physics"]["aep_mwh"]
    assert row["ml_aep_mwh"] == site_block["technical"]["ml"]["aep_mwh"]
    assert row["extrapolating"] is False

    action_statuses = {a["name"]: a["status"] for a in body["actions"]}
    assert action_statuses["understand.select_sites"] == "skipped"
    assert action_statuses["technical.get_site"] == "completed"
    assert action_statuses["technical.resource"] == "completed"
    assert action_statuses["technical.physics_yield"] == "completed"
    assert action_statuses["technical.ml_yield"] == "completed"
    assert action_statuses["financial.evaluate_site"] == "completed"
    assert action_statuses["compare.rank_sites"] == "completed"
    assert action_statuses["report.build_sections"] == "completed"
    assert action_statuses["report.generate_narrative"] == "completed"
    assert "understand.rank_bangladesh_sites" not in action_statuses

    # Also confirm Sirajganj flags extrapolating=True when evaluated directly.
    siraj = bd_sites["Sirajganj"]
    r2 = client.post(
        URL,
        json={"question": "Check Sirajganj.", "site_ids": [str(siraj.id)]},
        headers=auth_headers,
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["sites"][0]["extrapolating"] is True
    assert b2["ranking"][0]["extrapolating"] is True


def test_advisor_supplied_multiple_sites_ranks_by_physics_cf_desc(
    client, auth_headers, bd_sites, fake_groq
):
    completions = fake_groq()
    cox = bd_sites["Cox's Bazar"]
    siraj = bd_sites["Sirajganj"]

    # Pass Sirajganj first to prove compare sorts by physics_cf descending.
    r = client.post(
        URL,
        json={
            "question": "Compare Sirajganj and Cox's Bazar.",
            "site_ids": [str(siraj.id), str(cox.id)],
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(completions.calls) == 1
    assert len(body["sites"]) == 2
    assert len(body["ranking"]) == 2

    first, second = body["ranking"]
    assert first["rank"] == 1
    assert first["total"] == 2
    assert first["name"] == "Cox's Bazar"
    assert first["sort_metric"] == "physics_cf"
    assert first["note"] is None
    assert first["extrapolating"] is False
    assert first["physics_cf"] > second["physics_cf"]
    assert second["rank"] == 2
    assert second["name"] == "Sirajganj"
    assert second["extrapolating"] is True
    assert second["ml_aep_mwh"] > 0 and second["physics_aep_mwh"] > 0


def test_advisor_omitted_site_ids_uses_at_most_two_llm_calls(
    client, auth_headers, bd_sites, fake_groq
):
    cox = bd_sites["Cox's Bazar"]
    teknaf = bd_sites["Teknaf"]
    hallucinated_id = str(uuid.uuid4())
    selection_json = json.dumps(
        {
            "site_ids": [str(cox.id), hallucinated_id, str(teknaf.id)],
            "language": "en",
            "intent": "compare",
        }
    )
    completions = fake_groq(
        replies=[
            selection_json,
            "Cox's Bazar vs Teknaf comparison (demo screening data, not bankable).",
        ]
    )

    r = client.post(
        URL,
        json={"question": "Compare Cox's Bazar and Teknaf wind potential."},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(completions.calls) == 2
    assert [s["site_id"] for s in body["sites"]] == [str(cox.id), str(teknaf.id)]
    action_names = [a["name"] for a in body["actions"]]
    assert "understand.list_sites" in action_names
    assert "understand.select_sites" in action_names
    assert "compare.rank_sites" in action_names
    assert "report.build_sections" in action_names
    assert "report.generate_narrative" in action_names
    select_action = next(a for a in body["actions"] if a["name"] == "understand.select_sites")
    assert select_action["status"] == "completed"


def test_advisor_best_sites_intent_calls_ranking_service_and_logs_action(
    client, auth_headers, bd_sites, fake_groq, monkeypatch
):
    rank_calls: list[dict] = []
    real_rank = ranking_service.rank_bangladesh_sites

    def spy_rank(*args, **kwargs):
        rank_calls.append(kwargs)
        return real_rank(*args, **kwargs)

    monkeypatch.setattr(ranking_service, "rank_bangladesh_sites", spy_rank)
    completions = fake_groq(
        replies=[
            json.dumps({"site_ids": [], "language": "en", "intent": "best_sites"}),
            "Top Bangladesh sites (demo screening data, not bankable).",
        ]
    )

    r = client.post(
        URL,
        json={"question": "Which of my sites are the best wind sites?"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(completions.calls) == 2
    assert len(rank_calls) == 1
    assert len(body["sites"]) == 5
    assert len(body["ranking"]) == 5
    action_statuses = {a["name"]: a["status"] for a in body["actions"]}
    assert action_statuses["understand.rank_bangladesh_sites"] == "completed"


@pytest.mark.parametrize(
    "payload",
    [
        {"question": ""},
        {"question": "   \n\t  "},
        {"question": "x" * 1001},
        {"question": "Check sites", "site_ids": [str(uuid.uuid4()) for _ in range(6)]},
        {"question": "Check sites", "language": "fr"},
        {"question": "Check sites", "unexpected": 123},
    ],
)
def test_advisor_input_bounds_and_validation(client, auth_headers, fake_groq, payload):
    fake_groq()
    r = client.post(URL, json=payload, headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_advisor_partial_failure_unknown_site_and_service_error(
    client, auth_headers, bd_sites, fake_groq, monkeypatch
):
    cox = bd_sites["Cox's Bazar"]
    siraj = bd_sites["Sirajganj"]
    unknown_id = str(uuid.uuid4())
    fake_groq()

    # Case 1: unknown site_id alongside valid site_id -> 200 with failed get_site action.
    r1 = client.post(
        URL,
        json={"question": "Compare these sites.", "site_ids": [str(cox.id), unknown_id]},
        headers=auth_headers,
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert [s["site_id"] for s in b1["sites"]] == [str(cox.id)]
    assert any(a["name"] == "technical.get_site" and a["status"] == "failed" for a in b1["actions"])

    # Case 2: ML service fails on Sirajganj while Cox's Bazar succeeds -> no half-populated site.
    real_ml = ml_service.compute_site_yield_ml

    def flaky_ml(db_session, site, **kwargs):
        if site.id == siraj.id:
            raise RuntimeError("simulated ML error")
        return real_ml(db_session, site, **kwargs)

    monkeypatch.setattr(ml_service, "compute_site_yield_ml", flaky_ml)
    r2 = client.post(
        URL,
        json={
            "question": "Compare Cox's Bazar and Sirajganj.",
            "site_ids": [str(cox.id), str(siraj.id)],
        },
        headers=auth_headers,
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert [s["site_id"] for s in b2["sites"]] == [str(cox.id)]
    assert any(a["name"] == "technical.ml_yield" and a["status"] == "failed" for a in b2["actions"])


def test_advisor_groq_model_fallback_and_errors(client, auth_headers, bd_sites, fake_groq):
    models = chat_service.get_models()
    cox = bd_sites["Cox's Bazar"]
    payload = {"question": "Summarize Cox's Bazar.", "site_ids": [str(cox.id)]}

    # Retryable 429 and timeout fall back to later model.
    completions = fake_groq(
        fail={
            models[0]: _status_error(429),
            models[1]: _timeout_error(),
        }
    )
    r = client.post(URL, json=payload, headers=auth_headers)
    assert r.status_code == 200
    assert [c["model"] for c in completions.calls] == models[:3]

    # Decommissioned 400 falls back; generic 400 returns 502 CHAT_UNAVAILABLE.
    decomm = _status_error(
        400,
        body={"error": {"code": "model_decommissioned", "message": "Model retired"}},
    )
    completions_decomm = fake_groq(fail={models[0]: decomm})
    assert client.post(URL, json=payload, headers=auth_headers).status_code == 200
    assert [c["model"] for c in completions_decomm.calls] == models[:2]

    bad_req = _status_error(400, body={"error": {"code": "invalid_request", "message": "bad"}})
    fake_groq(fail={models[0]: bad_req})
    r_bad = client.post(URL, json=payload, headers=auth_headers)
    assert r_bad.status_code == 502
    assert r_bad.json()["error"]["code"] == "CHAT_UNAVAILABLE"

    # All models failing -> 503 CHAT_UNAVAILABLE.
    fake_groq(fail={m: _status_error(503) for m in models})
    r_all = client.post(URL, json=payload, headers=auth_headers)
    assert r_all.status_code == 503
    assert r_all.json()["error"]["code"] == "CHAT_UNAVAILABLE"


def test_advisor_memory_logging_startup_and_first_call_only(db, admin_user, fake_groq, capsys):
    advisor_service.reset_first_call_memory_log()
    cox = site_service.seed_bd_sites(db, admin_user)[2][0]
    fake_groq()

    test_app = create_app()
    capsys.readouterr()
    with TestClient(test_app, raise_server_exceptions=False) as local_client:
        login_resp = local_client.post(
            "/api/v1/auth/login",
            json={"email": "admin@example.com", "password": "correct-horse-battery"},
        )
        assert login_resp.status_code == 200
        headers = {"Authorization": f"Bearer {login_resp.json()['accessToken']}"}

        r1 = local_client.post(
            URL,
            json={"question": "Check Cox's Bazar.", "site_ids": [str(cox.id)]},
            headers=headers,
        )
        assert r1.status_code == 200

        r2 = local_client.post(
            URL,
            json={"question": "Check Cox's Bazar again.", "site_ids": [str(cox.id)]},
            headers=headers,
        )
        assert r2.status_code == 200

    captured = capsys.readouterr().out.splitlines()
    mem_records = []
    for line in captured:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("msg") == "process memory":
            mem_records.append(entry)

    phases = [rec.get("phase") for rec in mem_records]
    assert "startup" in phases
    assert phases.count("first_advisor_call") == 1
    for rec in mem_records:
        assert "rss_mb" in rec and isinstance(rec["rss_mb"], (int, float))
        assert "peak_rss_mb" in rec


def test_advisor_openapi_registered_and_chat_unchanged(app):
    paths = app.openapi()["paths"]
    assert "/api/v1/advisor" in paths
    assert "post" in paths["/api/v1/advisor"]
    assert "/api/v1/chat" in paths
    assert "/api/v1/chat/stream" in paths
    assert AdvisorOut.model_fields["disclaimer"].default == DEMO_DISCLAIMER


def test_advisor_financial_overrides_and_both_scenarios(client, auth_headers, bd_sites, fake_groq):
    completions = fake_groq()
    cox = bd_sites["Cox's Bazar"]
    overrides = {
        "tariff_bdt_per_mwh": 15000.0,
        "discount_rate": 0.0,
        "project_life_years": 15,
    }
    r = client.post(
        URL,
        json={
            "question": "Evaluate Cox's Bazar financials with 15,000 BDT/MWh tariff.",
            "site_ids": [str(cox.id)],
            "assumptions": overrides,
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(completions.calls) == 1
    assert body["report"]["disclaimer"] == DEMO_DISCLAIMER
    assert len(body["report"]["sections"]) >= 1

    site_block = body["sites"][0]
    fin = site_block["financial"]
    assert fin["assumptions"]["tariff_bdt_per_mwh"] == 15000.0
    assert fin["assumptions"]["discount_rate"] == 0.0
    assert fin["assumptions"]["project_life_years"] == 15
    assert fin["assumptions"]["capex_bdt_per_mw"] == 180_000_000.0

    expected = financial_service.evaluate_site_financials(
        physics_aep_mwh=site_block["technical"]["physics"]["aep_mwh"],
        ml_aep_mwh=site_block["technical"]["ml"]["aep_mwh"],
        n_turbines=site_block["technical"]["physics"]["n_turbines"],
        rated_power_kw=site_block["technical"]["physics"]["rated_power_kw"],
        overrides=financial_service.FinancialAssumptionsOverride(**overrides),
    )
    assert fin["physics"] == expected.physics.model_dump(mode="json")
    assert fin["ml"] == expected.ml.model_dump(mode="json")
    assert "irr" in fin["physics"] and "irr" in fin["ml"]
    assert "dscr" not in json.dumps(fin).lower()


@pytest.mark.parametrize(
    "bad_assumptions",
    [
        {"capex_bdt_per_mw": 0},
        {"capex_bdt_per_mw": -1000},
        {"fixed_opex_bdt_per_mw_year": -1},
        {"variable_opex_bdt_per_mwh": -5},
        {"tariff_bdt_per_mwh": -1},
        {"discount_rate": -0.01},
        {"discount_rate": 1.01},
        {"project_life_years": 0},
        {"project_life_years": 41},
        {"degradation_per_year": -0.001},
        {"degradation_per_year": 0.051},
        {"irr_target": 0.12},
    ],
)
def test_advisor_financial_override_bounds_validation(
    client, auth_headers, fake_groq, bad_assumptions
):
    fake_groq()
    r = client.post(
        URL,
        json={"question": "Check financial bounds.", "assumptions": bad_assumptions},
        headers=auth_headers,
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_advisor_financial_partial_failure_records_failed_action(
    client, auth_headers, bd_sites, fake_groq, monkeypatch
):
    cox = bd_sites["Cox's Bazar"]
    teknaf = bd_sites["Teknaf"]
    fake_groq()

    real_eval = financial_service.evaluate_site_financials
    calls = {"count": 0}

    def flaky_financial(**kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("simulated financial error")
        return real_eval(**kwargs)

    monkeypatch.setattr(financial_service, "evaluate_site_financials", flaky_financial)

    r = client.post(
        URL,
        json={
            "question": "Compare Cox's Bazar and Teknaf financially.",
            "site_ids": [str(cox.id), str(teknaf.id)],
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["sites"]) == 2
    assert body["sites"][0]["financial"] is not None
    assert body["sites"][1]["financial"] is None
    fin_actions = [a for a in body["actions"] if a["name"] == "financial.evaluate_site"]
    assert [a["status"] for a in fin_actions] == ["completed", "failed"]


def test_advisor_financial_zero_turbines_gives_null_lcoe(client, auth_headers, fake_groq):
    fake_groq()
    create_resp = client.post(
        "/api/v1/sites",
        json={
            "name": "ZZ-SMOKE-Empty-Site",
            "lat": 21.4272,
            "lon": 92.0058,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    empty_site_id = create_resp.json()["id"]
    cleared = client.put(
        f"/api/v1/sites/{empty_site_id}/turbines",
        json=[],
        headers=auth_headers,
    )
    assert cleared.status_code == 200, cleared.text

    r = client.post(
        URL,
        json={"question": "Evaluate empty site.", "site_ids": [empty_site_id]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    fin = r.json()["sites"][0]["financial"]
    assert fin["capacity_mw"] == 0.0
    assert fin["physics"]["lcoe_bdt_per_mwh"] is None
    assert fin["physics"]["lcoe_note"]
    assert fin["ml"]["lcoe_bdt_per_mwh"] is None
    assert fin["ml"]["lcoe_note"]


# ------------------------------------------------------------------ deep analysis (opt-in)

OK_FIN = "Break-even tariff is the key sensitivity (demo screening data, not bankable)."
OK_CMP = "Nearest peers are close in wind speed (demo screening data, not bankable)."
OK_ANS = "Summary (demo screening data, not bankable)."


def _deep_body(site):
    return {
        "question": "Financial and peer comparison",
        "site_ids": [str(site.id)],
        "deep_analysis": True,
    }


def test_deep_analysis_off_by_default_has_no_insights(client, auth_headers, bd_sites, fake_groq):
    completions = fake_groq()
    cox = bd_sites["Cox's Bazar"]
    r = client.post(URL, json={"question": "x", "site_ids": [str(cox.id)]}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["financial_insight"] is None
    assert r.json()["comparison_insight"] is None
    assert len(completions.calls) == 1


def test_deep_analysis_adds_two_grounded_llm_calls(client, auth_headers, bd_sites, fake_groq):
    completions = fake_groq(replies=[OK_FIN, OK_CMP, OK_ANS])
    r = client.post(URL, json=_deep_body(bd_sites["Cox's Bazar"]), headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(completions.calls) == 3
    fin, cmp_ = body["financial_insight"], body["comparison_insight"]
    assert fin["status"] == "ok" and fin["text"] == OK_FIN
    assert cmp_["status"] == "ok" and cmp_["text"] == OK_CMP
    # the model was shown exactly the facts that are returned
    shown = json.loads(completions.calls[0]["messages"][1]["content"])["FACTS"]
    assert shown == fin["facts"]
    cases = {c["case"]: c for c in fin["facts"][0]["cases"]}
    assert cases["tariff -20%"]["physics_npv_bdt"] < cases["base"]["physics_npv_bdt"]
    assert cases["capex +20%"]["physics_npv_bdt"] < cases["base"]["physics_npv_bdt"]
    assert (
        cases["combined downside (capex +20%, tariff -20%)"]["physics_npv_bdt"]
        < cases["base"]["physics_npv_bdt"]
    )
    # peers: BD and international groups, every peer from the reference data
    peers = cmp_["facts"][0]
    assert peers["bangladesh"]["count"] == 10
    assert peers["international_us_eia923"]["count"] == 30
    assert len(peers["international_us_eia923"]["nearest_by_wind_speed"]) == 3
    names = [a["name"] for a in body["actions"]]
    assert "financial.llm_commentary" in names and "comparison.llm_commentary" in names


def test_break_even_tariff_gives_zero_npv(client, auth_headers, bd_sites, fake_groq):
    from app.services import financial_service

    fake_groq(replies=[OK_FIN, OK_CMP, OK_ANS])
    r = client.post(URL, json=_deep_body(bd_sites["Cox's Bazar"]), headers=auth_headers)
    fin = r.json()["financial_insight"]["facts"][0]
    site = r.json()["sites"][0]
    phys = site["technical"]["physics"]
    be = fin["physics_breakeven_tariff_bdt_per_mwh"]
    check = financial_service.evaluate_site_financials(
        physics_aep_mwh=phys["aep_mwh"],
        ml_aep_mwh=site["technical"]["ml"]["aep_mwh"],
        n_turbines=phys["n_turbines"],
        rated_power_kw=phys["rated_power_kw"],
        overrides=FinancialAssumptionsOverride(tariff_bdt_per_mwh=be),
    )
    assert abs(check.physics.npv_bdt) < 0.001 * abs(fin["cases"][0]["physics_npv_bdt"]) + 1e6


def test_deep_analysis_rejects_invented_number_explicitly(
    client, auth_headers, bd_sites, fake_groq
):
    bad = "Tariffs in the region are 98765 BDT per MWh now (demo screening data, not bankable)."
    fake_groq(replies=[bad, bad, OK_CMP, OK_ANS])  # first answer + the corrective retry
    r = client.post(URL, json=_deep_body(bd_sites["Cox's Bazar"]), headers=auth_headers)
    assert r.status_code == 200, r.text
    fin = r.json()["financial_insight"]
    assert fin["status"] == "failed" and fin["text"] is None
    assert fin["error_code"] == "AGENT_OUTPUT_INVALID"
    assert "98765" in fin["error_message"]
    assert r.json()["comparison_insight"]["status"] == "ok"  # one failure does not hide the other
    assert r.json()["answer"] == OK_ANS


def test_deep_analysis_rejects_missing_disclaimer(client, auth_headers, bd_sites, fake_groq):
    nope = "Looks great, go build it."
    fake_groq(replies=[OK_FIN, nope, nope, OK_ANS])  # first answer + the corrective retry
    r = client.post(URL, json=_deep_body(bd_sites["Cox's Bazar"]), headers=auth_headers)
    cmp_ = r.json()["comparison_insight"]
    assert cmp_["status"] == "failed" and cmp_["error_code"] == "AGENT_OUTPUT_INVALID"
    assert "disclaimer" in cmp_["error_message"]
