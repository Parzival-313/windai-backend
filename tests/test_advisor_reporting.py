"""PB3 tests: Reporting node structured sections, omission rules, and bilingual narrative."""

import copy
import json
import uuid
from types import SimpleNamespace

import pytest

from app.api.routers import advisor as advisor_router
from app.reports import advisor_report
from app.schemas.advisor import ASSUMPTION_LABEL, ML_FINANCIAL_CAVEAT
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import advisor_service, financial_service, site_service

URL = "/api/v1/advisor"


def _completion_response(content: str | None):
    msg = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeReportingCompletions:
    def __init__(
        self,
        *,
        replies: list[str] | None = None,
        default_text: str = "Report narrative.",
    ):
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
        content = self._replies.pop(0) if self._replies else self.default_text
        return _completion_response(content)


@pytest.fixture
def fake_groq(monkeypatch):
    def install(
        *,
        replies: list[str] | None = None,
        default_text: str = "Report narrative (demo screening data, not bankable).",
    ) -> FakeReportingCompletions:
        completions = FakeReportingCompletions(replies=replies, default_text=default_text)
        fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        monkeypatch.setattr(advisor_router, "_client", lambda: fake)
        return completions

    return install


@pytest.fixture
def bd_sites(db, admin_user):
    seeded = site_service.seed_bd_sites(db, admin_user)
    return {site.name: site for site, _ in seeded}


def _sections_by_key(report_dict: dict) -> dict[str, dict]:
    return {sec["key"]: sec for sec in report_dict["sections"]}


def test_advisor_report_sections_match_exact_numbers_and_omit_forecast(
    client, auth_headers, bd_sites, fake_groq
):
    completions = fake_groq()
    cox = bd_sites["Cox's Bazar"]
    siraj = bd_sites["Sirajganj"]

    r = client.post(
        URL,
        json={
            "question": "Compare Cox's Bazar and Sirajganj technical and financial screening.",
            "site_ids": [str(cox.id), str(siraj.id)],
            "language": "en",
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(completions.calls) == 1

    report = body["report"]
    assert report["language"] == "en"
    assert report["disclaimer"] == DEMO_DISCLAIMER

    sections = _sections_by_key(report)
    assert list(sections.keys()) == [
        "site_overview",
        "wind_resource",
        "yield_comparison",
        "financial",
        "data_sources",
        "limitations",
        "disclaimer",
    ]
    assert "forecast" not in sections

    serialized_report = json.dumps(report).lower()
    for forbidden in ("p50", "p75", "p90", "irr", "dscr"):
        assert forbidden not in serialized_report

    # Exact match: site_overview
    overview_sites = sections["site_overview"]["data"]["sites"]
    assert sections["site_overview"]["data"]["site_count"] == 2
    for resp_site, rep_site in zip(body["sites"], overview_sites, strict=True):
        assert rep_site["site_id"] == resp_site["site_id"]
        assert rep_site["name"] == resp_site["name"]
        assert rep_site["extrapolating"] is resp_site["extrapolating"]
        assert rep_site["turbine_class_id"] == resp_site["technical"]["physics"]["turbine_class_id"]
        assert rep_site["n_turbines"] == resp_site["technical"]["physics"]["n_turbines"]
        assert rep_site["rated_power_kw"] == resp_site["technical"]["physics"]["rated_power_kw"]
        assert rep_site["capacity_mw"] == resp_site["financial"]["capacity_mw"]

    # Exact match: wind_resource
    for resp_site, rep_res in zip(
        body["sites"], sections["wind_resource"]["data"]["sites"], strict=True
    ):
        tech_res = resp_site["technical"]["resource"]
        assert rep_res["site_id"] == resp_site["site_id"]
        assert rep_res["mean_ws_ms"] == tech_res["mean_ws_ms"]
        assert rep_res["weibull_k"] == tech_res["weibull_k"]
        assert rep_res["weibull_a"] == tech_res["weibull_a"]
        assert rep_res["dominant_dir_deg"] == tech_res["dominant_dir_deg"]
        assert rep_res["air_density"] == tech_res["air_density"]
        assert rep_res["matched_reference"] == tech_res["matched_reference"]

    # Exact match: yield_comparison (including ranking)
    yield_data = sections["yield_comparison"]["data"]
    assert yield_data["ranking"] == body["ranking"]
    for resp_site, rep_yield in zip(body["sites"], yield_data["sites"], strict=True):
        assert rep_yield["site_id"] == resp_site["site_id"]
        assert rep_yield["extrapolating"] is resp_site["extrapolating"]
        assert rep_yield["physics"] == resp_site["technical"]["physics"]
        assert rep_yield["ml"] == resp_site["technical"]["ml"]

    # Exact match: financial
    fin_data = sections["financial"]["data"]
    assert fin_data["currency"] == "BDT"
    assert fin_data["assumption_label"] == ASSUMPTION_LABEL
    assert fin_data["ml_caveat"] == ML_FINANCIAL_CAVEAT
    assert fin_data["assumptions"] == body["sites"][0]["financial"]["assumptions"]
    for resp_site, rep_fin in zip(body["sites"], fin_data["sites"], strict=True):
        assert rep_fin["site_id"] == resp_site["site_id"]
        assert rep_fin["capacity_mw"] == resp_site["financial"]["capacity_mw"]
        assert rep_fin["physics"] == resp_site["financial"]["physics"]
        assert rep_fin["ml"] == resp_site["financial"]["ml"]

    # Exact match: data_sources, limitations (extrapolating flag), disclaimer
    assert sections["data_sources"]["data"]["sources"] == body["sources"]
    assert sections["limitations"]["data"]["extrapolating_sites"] == ["Sirajganj"]
    lim_items = sections["limitations"]["data"]["items"]
    assert any("Extrapolating (Sirajganj)" in item for item in lim_items)
    assert sections["disclaimer"]["data"]["text"] == DEMO_DISCLAIMER


def test_advisor_report_omits_missing_and_failed_sections_without_placeholders(
    client, auth_headers, bd_sites, fake_groq, monkeypatch
):
    cox = bd_sites["Cox's Bazar"]
    teknaf = bd_sites["Teknaf"]
    fake_groq()

    # Case 1: Unknown site -> no sites evaluated; only limitations + disclaimer exist.
    r_empty = client.post(
        URL,
        json={"question": "Evaluate unknown site.", "site_ids": [str(uuid.uuid4())]},
        headers=auth_headers,
    )
    assert r_empty.status_code == 200, r_empty.text
    empty_sections = _sections_by_key(r_empty.json()["report"])
    assert list(empty_sections.keys()) == ["limitations", "disclaimer"]
    empty_failed = empty_sections["limitations"]["data"]["failed_actions"]
    assert empty_failed[0]["name"] == "technical.get_site"

    # Case 2: All financial evaluations fail -> financial section omitted, failed_actions listed.
    def always_fail(**kwargs):
        raise RuntimeError("financial failure")

    with monkeypatch.context() as m:
        m.setattr(financial_service, "evaluate_site_financials", always_fail)
        r_no_fin = client.post(
            URL,
            json={"question": "Check Cox's Bazar.", "site_ids": [str(cox.id)]},
            headers=auth_headers,
        )
    assert r_no_fin.status_code == 200, r_no_fin.text
    no_fin_sections = _sections_by_key(r_no_fin.json()["report"])
    assert "financial" not in no_fin_sections
    assert "yield_comparison" in no_fin_sections
    assert no_fin_sections["limitations"]["data"]["failed_actions"] == [
        {
            "name": "financial.evaluate_site",
            "summary": "Failed to compute financial screening metrics for 'Cox's Bazar'.",
        }
    ]

    # Case 3: Partial financial failure (1 of 2 sites fails) -> only succeeding site included.
    real_eval = financial_service.evaluate_site_financials
    calls = {"count": 0}

    def second_fails(**kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("teknaf financial error")
        return real_eval(**kwargs)

    with monkeypatch.context() as m:
        m.setattr(financial_service, "evaluate_site_financials", second_fails)
        r_partial = client.post(
            URL,
            json={
                "question": "Compare Cox's Bazar and Teknaf.",
                "site_ids": [str(cox.id), str(teknaf.id)],
            },
            headers=auth_headers,
        )
    assert r_partial.status_code == 200, r_partial.text
    partial_sections = _sections_by_key(r_partial.json()["report"])
    fin_sites = partial_sections["financial"]["data"]["sites"]
    assert [s["site_id"] for s in fin_sites] == [str(cox.id)]
    partial_failed = partial_sections["limitations"]["data"]["failed_actions"]
    assert partial_failed[0]["name"] == "financial.evaluate_site"


def test_advisor_report_zero_turbines_and_direct_forecast_omission(
    client, auth_headers, fake_groq
):
    fake_groq()
    created = client.post(
        "/api/v1/sites",
        json={"name": "ZZ-SMOKE-Report-Zero", "lat": 21.4272, "lon": 92.0058, "model": "g36"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_id = created.json()["id"]
    cleared = client.put(f"/api/v1/sites/{site_id}/turbines", json=[], headers=auth_headers)
    assert cleared.status_code == 200, cleared.text

    r = client.post(
        URL,
        json={"question": "Check empty site report.", "site_ids": [site_id]},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    sections = _sections_by_key(r.json()["report"])
    fin_site = sections["financial"]["data"]["sites"][0]
    assert fin_site["physics"]["lcoe_bdt_per_mwh"] is None
    assert fin_site["physics"]["lcoe_note"]
    assert fin_site["ml"]["lcoe_bdt_per_mwh"] is None
    assert any("Zero turbines placed" in item for item in sections["limitations"]["data"]["items"])

    direct_report = advisor_report.build_advisor_report(
        language="en",
        sites=[],
        ranking=[],
        actions=[],
        sources=[],
        forecast=None,
    )
    assert [sec.key for sec in direct_report.sections] == ["limitations", "disclaimer"]


def test_advisor_report_bilingual_narrative_and_max_two_llm_calls(
    client, auth_headers, bd_sites, fake_groq
):
    cox = bd_sites["Cox's Bazar"]
    bn_narrative = (
        "কক্সবাজার সাইটের রক্ষণশীল পদার্থবিজ্ঞান ও এমএল ফলাফল। "
        "এটি ডেমো স্ক্রিনিং ডেটা, ব্যাংকেবল নয়।"
    )

    # 1) Explicit Bangla language with supplied site_ids (1 LLM call).
    completions_bn = fake_groq(replies=[bn_narrative])
    r_bn = client.post(
        URL,
        json={
            "question": "Summarize Cox's Bazar in Bangla.",
            "site_ids": [str(cox.id)],
            "language": "bn",
        },
        headers=auth_headers,
    )
    assert r_bn.status_code == 200, r_bn.text
    body_bn = r_bn.json()
    assert body_bn["language"] == "bn"
    assert body_bn["report"]["language"] == "bn"
    assert body_bn["answer"] == bn_narrative
    assert len(completions_bn.calls) == 1

    bn_call = completions_bn.calls[0]
    assert advisor_service.ANSWER_MAX_TOKENS >= 1400
    assert bn_call["max_tokens"] == advisor_service.ANSWER_MAX_TOKENS
    assert "বাংলা" in bn_call["messages"][0]["content"]
    user_payload_bn = json.loads(bn_call["messages"][1]["content"].split(":\n", 1)[1])
    assert set(user_payload_bn.keys()) == {"question", "language", "intent", "report"}
    assert user_payload_bn["report"] == body_bn["report"]

    # 2) Bangla script auto-detection without site_ids or language (still <= 2 LLM calls).
    selection_json = json.dumps(
        {"site_ids": [str(cox.id)], "language": "bn", "intent": "single_site"}
    )
    completions_auto = fake_groq(replies=[selection_json, bn_narrative])
    r_auto = client.post(
        URL,
        json={"question": "কক্সবাজারের বায়ু বিদ্যুৎ ও আর্থিক বিশ্লেষণ দেখাও।"},
        headers=auth_headers,
    )
    assert r_auto.status_code == 200, r_auto.text
    body_auto = r_auto.json()
    assert body_auto["language"] == "bn"
    assert body_auto["report"]["language"] == "bn"
    assert len(completions_auto.calls) == 2
    assert "বাংলা" in completions_auto.calls[1]["messages"][0]["content"]

    # 3) English narrative path checks system prompt instruction.
    completions_en = fake_groq(
        replies=["English screening report (demo screening data, not bankable)."]
    )
    r_en = client.post(
        URL,
        json={
            "question": "Summarize Cox's Bazar in English.",
            "site_ids": [str(cox.id)],
            "language": "en",
        },
        headers=auth_headers,
    )
    assert r_en.status_code == 200, r_en.text
    assert len(completions_en.calls) == 1
    assert "professional English" in completions_en.calls[0]["messages"][0]["content"]
