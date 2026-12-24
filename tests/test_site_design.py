"""Site design: suggestions, assistant-made sites, protection rules, chat tools.

The rules under test (user decision 2026-12-18): the assistant never edits or deletes a user or
seed site; edit = new variant, merge = new site (sources kept); delete = proposal + apply, and
only for assistant sites.
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest

from app.api.routers import chat as chat_router
from app.core.config import get_settings
from app.core.security import JWT_ISSUER
from app.models.user import User
from app.services import chat_service, design_tools, site_design_service, site_service

BASE = "/api/v1/site-design"


@pytest.fixture
def seeded(db, admin_user):
    return {s.name: s for s, _ in site_service.seed_bd_sites(db, admin_user)}


def _snapshot(client, headers, site_id) -> dict:
    r = client.get(f"/api/v1/sites/{site_id}", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    body.pop("updatedAt")
    return body


# --- origin ------------------------------------------------------------------------------


def test_origin_is_user_for_app_sites_and_seed_for_cli_sites(client, auth_headers, seeded):
    r = client.post(
        "/api/v1/sites", json={"name": "Mine", "lat": 22.0, "lon": 91.0}, headers=auth_headers
    )
    assert r.status_code == 201, r.text
    assert r.json()["origin"] == "user" and r.json()["derivedFrom"] == []
    assert {s.origin for s in seeded.values()} == {"seed"}


# --- suggestions ---------------------------------------------------------------------------


def test_suggestions_rank_the_region_and_save_nothing(client, auth_headers, seeded):
    before = client.get("/api/v1/sites", headers=auth_headers).json()
    r = client.get(f"{BASE}/suggestions?region=bay_of_bengal&limit=10", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    codes = [c["code"] for c in body["candidates"]]
    assert len(set(codes)) == 10 and all(c.startswith("grid_") for c in codes)
    top, search = body["candidates"][0], body["search"]
    assert search["cellsSearched"] > 3000 > search["cellsSuitable"] > 100
    assert top["metrics"]["physicsCf"] > search["bestReferenceCf"]
    assert "Not checked" in body["dataNote"]
    assert client.get("/api/v1/sites", headers=auth_headers).json() == before


def test_unknown_region_is_a_validation_error(client, auth_headers):
    r = client.get(f"{BASE}/suggestions?region=atlantis", headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["details"]["fields"][0]["field"] == "region"


def test_site_suggestions_change_nothing(client, auth_headers, seeded):
    sid = seeded["Cox's Bazar"].id
    before = _snapshot(client, auth_headers, sid)
    r = client.get(f"{BASE}/sites/{sid}/suggestions", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert {o["kind"] for o in r.json()["options"]} <= {"turbine_class", "location"}
    assert _snapshot(client, auth_headers, sid) == before


# --- creating ------------------------------------------------------------------------------


def test_best_site_is_a_new_assistant_site_at_the_top_candidate(client, auth_headers, seeded):
    top = client.get(f"{BASE}/suggestions", headers=auth_headers).json()["candidates"][0]
    r = client.post(f"{BASE}/best-site", json={}, headers=auth_headers)
    assert r.status_code == 201, r.text
    body = r.json()
    site = body["site"]
    assert site["origin"] == "assistant" and site["aiNote"]
    assert (site["lat"], site["lon"]) == (top["lat"], top["lon"])
    assert site["model"] == top["turbineClassId"]
    assert site["layoutInfo"]["relaxed"] is False  # radius grown to the standard spacing
    assert site["layoutInfo"]["placed"] == site["count"]
    assert body["metrics"]["physicsCf"] == top["metrics"]["physicsCf"]
    assert "3615 checked" in body["note"]
    again = client.post(f"{BASE}/best-site", json={}, headers=auth_headers).json()
    assert any("within" in w for w in again["warnings"])  # the first one is right there


@pytest.mark.parametrize(("model", "count", "mw"), [("g36", 17, 61.2), ("g45", 14, 63.0)])
def test_mw_target_rounds_the_count_up(client, auth_headers, model, count, mw):
    r = client.post(
        f"{BASE}/best-site", json={"targetMw": 60, "model": model}, headers=auth_headers
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["site"]["count"] == count
    assert body["metrics"]["installedCapacityMw"] == mw
    assert "illustrative assumption" in body["note"]


def test_mw_target_exact_multiple_is_not_rounded_up(client, auth_headers):
    r = client.get(f"{BASE}/suggestions?targetMw=36&model=g36", headers=auth_headers)
    assert r.json()["candidates"][0]["suggestedCount"] == 10


def test_budget_is_never_exceeded_and_ranks_by_energy(client, auth_headers):
    budget = 10_800_000_000  # 60 MW at the default 180M BDT per MW
    r = client.get(
        f"{BASE}/suggestions?budgetBdt={budget}&limit=10&priority=energy", headers=auth_headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["metric"] == "physics_aep_mwh"
    assert body["sizing"]["capexBdtPerMw"] == 180_000_000
    assert all(0 < c["estimatedCapexBdt"] <= budget for c in body["candidates"])
    aeps = [c["metrics"]["physicsAepMwh"] for c in body["candidates"]]
    assert aeps == sorted(aeps, reverse=True)


def test_budget_with_the_users_own_cost_per_mw(client, auth_headers):
    r = client.get(
        f"{BASE}/suggestions?budgetBdt=3600000000&capexBdtPerMw=100000000&model=g36",
        headers=auth_headers,
    )
    body = r.json()
    assert body["candidates"][0]["suggestedCount"] == 10
    assert body["sizing"]["capexLabel"] == "given by the user"


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("targetMw=60&count=5", "targetMw"),
        ("targetMw=5000", "targetMw"),
        ("budgetBdt=1000000", "budgetBdt"),
        ("targetMw=60&budgetBdt=5000000000", "budgetBdt"),
    ],
)
def test_impossible_targets_are_validation_errors(client, auth_headers, query, field):
    r = client.get(f"{BASE}/suggestions?{query}", headers=auth_headers)
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"]["fields"][0]["field"] == field


def test_chat_tool_takes_targets(db, admin_user):
    out = design_tools.execute(db, admin_user, "suggest_site_locations", {"target_mw": 60})
    assert all(c["metrics"]["installed_capacity_mw"] >= 60 for c in out["candidates"])
    out = design_tools.execute(db, admin_user, "create_best_site", {"budget_bdt": -5})
    assert out["error"] == "INVALID_ARGUMENTS"


def test_create_site_picks_direction_and_radius(client, auth_headers):
    r = client.post(
        f"{BASE}/sites",
        json={"lat": 21.45, "lon": 91.98, "model": "g45", "count": 30},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    site = r.json()["site"]
    assert site["layoutDir"] == 231  # Cox's Bazar dominant direction 231.19
    assert site["layoutInfo"]["relaxed"] is False and len(site["turbines"]) == 30


def test_names_are_made_unique(client, auth_headers):
    body = {"lat": 21.45, "lon": 91.98, "name": "Twin", "count": 5}
    a = client.post(f"{BASE}/sites", json=body, headers=auth_headers).json()["site"]
    b = client.post(f"{BASE}/sites", json=body, headers=auth_headers).json()["site"]
    assert (a["name"], b["name"]) == ("Twin", "Twin (2)")


def test_variant_is_new_and_leaves_the_source_untouched(client, auth_headers, seeded):
    src = seeded["Hatiya Island"]
    before = _snapshot(client, auth_headers, src.id)
    r = client.post(
        f"{BASE}/sites/{src.id}/variant", json={"model": "g62", "count": 30}, headers=auth_headers
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["site"]["id"] != str(src.id)
    assert body["site"]["derivedFrom"] == [str(src.id)]
    assert (body["site"]["model"], body["site"]["count"]) == ("g62", 30)
    assert body["comparedTo"][0]["turbineClassId"] == "g36"
    assert _snapshot(client, auth_headers, src.id) == before


def test_variant_without_changes_copies_exact_positions(client, auth_headers, seeded):
    src = seeded["Teknaf"]
    moved = client.patch(
        f"/api/v1/sites/{src.id}/turbines/T01",
        json={"lat": 20.87, "lon": 92.31},
        headers=auth_headers,
    )
    assert moved.status_code == 200, moved.text
    src_turbines = _snapshot(client, auth_headers, src.id)["turbines"]
    r = client.post(f"{BASE}/sites/{src.id}/variant", json={}, headers=auth_headers)
    assert r.status_code == 201, r.text
    copy = r.json()["site"]["turbines"]
    assert [(t["id"], t["lat"], t["lon"], t["manual"]) for t in copy] == [
        (t["id"], t["lat"], t["lon"], t["manual"]) for t in src_turbines
    ]


def test_merge_keeps_sources_and_every_turbine_position(client, auth_headers):
    a = client.post(
        f"{BASE}/sites", json={"lat": 22.50, "lon": 91.10, "count": 10}, headers=auth_headers
    ).json()["site"]
    b = client.post(
        f"{BASE}/sites",
        json={"lat": 22.52, "lon": 91.13, "count": 8, "model": "g45"},
        headers=auth_headers,
    ).json()["site"]
    ids = [a["id"], b["id"]]
    r = client.post(f"{BASE}/merge", json={"siteIds": ids}, headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["details"]["fields"][0]["type"] == "classes_differ"

    r = client.post(f"{BASE}/merge", json={"siteIds": ids, "model": "g36"}, headers=auth_headers)
    assert r.status_code == 201, r.text
    merged = r.json()["site"]
    assert merged["derivedFrom"] == ids and merged["count"] == 18
    positions = {(t["lat"], t["lon"]) for t in merged["turbines"]}
    assert positions == {(t["lat"], t["lon"]) for t in a["turbines"] + b["turbines"]}
    assert not any(t["outside"] for t in merged["turbines"])
    for sid in ids:  # sources kept
        assert client.get(f"/api/v1/sites/{sid}", headers=auth_headers).status_code == 200


def test_merge_of_far_apart_sites_is_refused(client, auth_headers, seeded):
    ids = [str(seeded["Teknaf"].id), str(seeded["Sirajganj"].id)]
    r = client.post(f"{BASE}/merge", json={"siteIds": ids}, headers=auth_headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "MERGE_NOT_POSSIBLE"


def test_assistant_site_limit(client, auth_headers, monkeypatch):
    monkeypatch.setattr(site_design_service, "MAX_ASSISTANT_SITES", 1)
    body = {"lat": 21.45, "lon": 91.98, "count": 5}
    assert client.post(f"{BASE}/sites", json=body, headers=auth_headers).status_code == 201
    r = client.post(f"{BASE}/sites", json=body, headers=auth_headers)
    assert r.status_code == 409 and r.json()["error"]["code"] == "AI_SITE_LIMIT"


# --- delete: proposal + apply ---------------------------------------------------------------


def test_user_and_seed_sites_cannot_be_proposed_for_deletion(client, auth_headers, seeded):
    mine = client.post(
        "/api/v1/sites", json={"name": "Mine", "lat": 22.0, "lon": 91.0}, headers=auth_headers
    ).json()
    for sid in (mine["id"], str(seeded["Teknaf"].id)):
        r = client.post(f"{BASE}/sites/{sid}/delete-proposal", headers=auth_headers)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "SITE_PROTECTED"


def test_delete_happens_only_on_apply(client, auth_headers):
    site = client.post(
        f"{BASE}/sites", json={"lat": 21.45, "lon": 91.98, "count": 5}, headers=auth_headers
    ).json()["site"]
    p = client.post(f"{BASE}/sites/{site['id']}/delete-proposal", headers=auth_headers)
    assert p.status_code == 200, p.text
    assert client.get(f"/api/v1/sites/{site['id']}", headers=auth_headers).status_code == 200

    pid = p.json()["proposalId"]
    bad = client.post(
        f"{BASE}/proposals/apply", json={"proposalId": pid + "x"}, headers=auth_headers
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "PROPOSAL_INVALID"

    r = client.post(f"{BASE}/proposals/apply", json={"proposalId": pid}, headers=auth_headers)
    assert r.status_code == 200 and r.json()["applied"] is True
    assert client.get(f"/api/v1/sites/{site['id']}", headers=auth_headers).status_code == 404


def test_proposal_is_bound_to_its_user_and_expires(client, auth_headers, db, admin_user):
    site = client.post(
        f"{BASE}/sites", json={"lat": 21.45, "lon": 91.98, "count": 5}, headers=auth_headers
    ).json()["site"]
    pid = client.post(f"{BASE}/sites/{site['id']}/delete-proposal", headers=auth_headers).json()[
        "proposalId"
    ]
    other = User(email="other-design@example.com", password_hash="x")
    db.add(other)
    db.commit()
    with pytest.raises(site_design_service.ProposalError) as exc:
        site_design_service.apply_proposal(db, other, pid)
    assert exc.value.status_code == 403

    now = datetime.now(UTC)
    expired = jwt.encode(
        {
            "type": site_design_service.PROPOSAL_TYPE,
            "act": "delete_site",
            "sub": str(admin_user.id),
            "site": site["id"],
            "iss": JWT_ISSUER,
            "aud": site_design_service.PROPOSAL_AUDIENCE,
            "iat": now - timedelta(hours=2),
            "exp": now - timedelta(hours=1),
        },
        get_settings().jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    r = client.post(f"{BASE}/proposals/apply", json={"proposalId": expired}, headers=auth_headers)
    assert r.status_code == 400
    assert r.json()["error"]["code"] in ("PROPOSAL_EXPIRED", "PROPOSAL_INVALID")


def test_a_proposal_is_not_an_access_token(client, auth_headers):
    site = client.post(
        f"{BASE}/sites", json={"lat": 21.45, "lon": 91.98, "count": 5}, headers=auth_headers
    ).json()["site"]
    pid = client.post(f"{BASE}/sites/{site['id']}/delete-proposal", headers=auth_headers).json()[
        "proposalId"
    ]
    r = client.get("/api/v1/sites", headers={"Authorization": f"Bearer {pid}"})
    assert r.status_code == 401


# --- chat tools -----------------------------------------------------------------------------


def test_design_tool_result_splits_into_model_view_and_site_action(db, admin_user, seeded):
    result = design_tools.execute(db, admin_user, "create_best_site", {})
    model_view, action = design_tools.split_action(result)
    assert "site_action" not in model_view and '"turbines":' not in json.dumps(model_view)
    assert action["type"] == "site_created" and action["site"]["origin"] == "assistant"
    assert len(action["site"]["turbines"]) == action["site"]["count"]


def test_design_tools_report_errors_not_raise(db, admin_user, seeded):
    r = design_tools.execute(db, admin_user, "propose_delete_site", {"site": "Teknaf"})
    assert r["error"] == "SITE_PROTECTED"
    r = design_tools.execute(db, admin_user, "create_site", {"lat": 999, "lon": 91})
    assert r["error"] == "INVALID_ARGUMENTS"
    r = design_tools.execute(db, admin_user, "merge_sites", {"sites": ["Nowhere", "Teknaf"]})
    assert r["error"] == "SITE_NOT_FOUND"


def test_stream_emits_site_action_and_hides_it_from_the_model(
    client, db, admin_user, auth_headers, seeded, monkeypatch
):
    from tests.test_chat_tools import (
        ScriptedAsyncCompletions,
        _parse_sse,
        _text_chunk,
        _tool_delta_chunk,
    )

    def handler(call_idx, call):
        if call_idx == 0:
            return [
                _tool_delta_chunk(
                    index=0,
                    call_id="c1",
                    name="create_best_site",
                    arguments='{"region": "bay_of_bengal"}',
                )
            ]
        tool_msg = next(m for m in call["messages"] if m["role"] == "tool")
        assert "site_action" not in tool_msg["content"]
        assert json.loads(tool_msg["content"])["site"]["origin"] == "assistant"
        return [_text_chunk("Created. demo screening data, not bankable.")]

    completions = ScriptedAsyncCompletions(handler)
    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )
    r = client.post(
        "/api/v1/chat/stream",
        json={
            "messages": [{"role": "user", "content": "Create the best site in the Bay of Bengal"}]
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    events = _parse_sse(r.text)
    actions = [e for e in events if isinstance(e, dict) and e["type"] == "site_action"]
    assert len(actions) == 1
    created = actions[0]["action"]["site"]
    assert created["origin"] == "assistant"
    assert client.get(f"/api/v1/sites/{created['id']}", headers=auth_headers).status_code == 200


def test_system_prompt_carries_the_design_rules():
    prompt = chat_service.SYSTEM_PROMPT
    assert "never edit or delete" in prompt and "propose_delete_site" in prompt
    assert "check_location" in prompt and "not checked" in prompt
