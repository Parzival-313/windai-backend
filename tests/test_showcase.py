"""The /docs page: who sees it and when, editing, versions, photos, safe text, live numbers."""

import json
from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from PIL import Image

from app.core import security
from app.models.showcase import ShowcaseSettings, ShowcaseView
from app.models.user import User
from app.services import auth_service, rich_text, showcase_live, showcase_service, wind_facts

BASE = "/api/v1/showcase"
ADMIN = BASE + "/admin"


@pytest.fixture(autouse=True)
def _fresh():
    showcase_live.forget()


def _access(client, headers, **body):
    r = client.put(f"{ADMIN}/access", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _photo(size=(900, 1600), kind="JPEG", mode="RGB"):
    buffer = BytesIO()
    Image.new(mode, size, "red").save(buffer, kind)
    return buffer.getvalue()


# --- access -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "year"),
    [
        (datetime(2026, 1, 5, tzinfo=UTC), 2026),
        (datetime(2026, 6, 14, 17, 59, tzinfo=UTC), 2026),
        (datetime(2026, 6, 14, 18, 1, tzinfo=UTC), 2027),
        (datetime(2026, 12, 25, tzinfo=UTC), 2027),
    ],
)
def test_default_window_is_10_to_14_june_in_bangladesh_time(now, year):
    starts, ends = showcase_service.default_window(now)
    assert starts.astimezone(showcase_service.DHAKA).isoformat() == f"{year}-06-10T00:00:00+06:00"
    assert ends.astimezone(showcase_service.DHAKA).isoformat() == f"{year}-06-14T23:59:00+06:00"


def test_open_exactly_inside_the_window():
    starts, ends = showcase_service.default_window(datetime(2027, 1, 1, tzinfo=UTC))
    row = ShowcaseSettings(mode="scheduled", starts_at=starts, ends_at=ends)
    second = timedelta(seconds=1)
    states = [
        showcase_service.is_open(row, t)
        for t in (starts - second, starts, ends + 59 * second, ends + 60 * second)
    ]
    assert states == [False, True, True, False]


def test_new_page_waits_for_its_window_and_leaks_nothing(client, db):
    for path in ("", "/live", "/export.md"):
        r = client.get(BASE + path)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "SHOWCASE_CLOSED"
        assert set(r.json()["error"]["details"]) == {"opensAt"}
        assert "sections" not in r.text


def test_on_off_and_schedule(client, auth_headers):
    now = datetime.now(UTC)
    assert _access(client, auth_headers, mode="on")["isOpen"]
    assert client.get(BASE).status_code == 200
    _access(client, auth_headers, mode="off")
    assert client.get(BASE).json()["error"]["details"] == {}
    past = {
        "startsAt": (now - timedelta(days=2)).isoformat(),
        "endsAt": (now - timedelta(days=1)).isoformat(),
    }
    assert not _access(client, auth_headers, mode="scheduled", **past)["isOpen"]
    assert client.get(BASE).status_code == 403
    out = _access(client, auth_headers, mode="scheduled", startsAt=now.isoformat(), durationHours=2)
    assert out["isOpen"]
    length = datetime.fromisoformat(out["endsAt"]) - datetime.fromisoformat(out["startsAt"])
    assert length == timedelta(hours=2)
    assert client.get(BASE).status_code == 200


def test_bad_window_is_refused_and_changes_nothing(client, auth_headers):
    now = datetime.now(UTC)
    body = {
        "mode": "scheduled",
        "startsAt": now.isoformat(),
        "endsAt": (now - timedelta(hours=1)).isoformat(),
    }
    r = client.put(f"{ADMIN}/access", json=body, headers=auth_headers)
    assert (r.status_code, r.json()["error"]["code"]) == (400, "WINDOW_INVALID")
    no_zone = {
        "mode": "scheduled",
        "startsAt": "2027-06-10T00:00:00",
        "endsAt": "2027-06-11T00:00:00",
    }
    assert client.put(f"{ADMIN}/access", json=no_zone, headers=auth_headers).status_code == 422


ROUTES = [
    ("get", "/state", None),
    ("get", "", None),
    ("get", "/preview", None),
    ("put", "/access", {"mode": "on"}),
    ("put", "/draft", {}),
    ("post", "/publish", {"revision": 1}),
    ("post", "/versions/1/restore", None),
    ("post", "/draft/built-in", None),
    ("post", "/photos", None),
]


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_admin_routes_need_an_admin(client, db, admin_user, method, path, body):
    db.add(User(email="u@example.com", password_hash=security.hash_password("long-enough-pass-1")))
    db.commit()
    assert client.request(method, ADMIN + path, json=body).status_code == 401
    login = {"email": "u@example.com", "password": "long-enough-pass-1"}
    token = client.post("/api/v1/auth/login", json=login).json()["accessToken"]
    r = client.request(
        method, ADMIN + path, json=body, headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "ADMIN_ONLY"


def test_roles(db, admin_user):
    assert admin_user.role == "super_admin"
    db.add(User(email="u@example.com", password_hash="x"))
    db.commit()
    assert auth_service.set_role(db, "U@example.com", "admin").role == "admin"
    with pytest.raises(auth_service.ConflictError):
        auth_service.set_role(db, admin_user.email, "user")


# --- editing -------------------------------------------------------------------------------


def _state(client, headers):
    r = client.get(ADMIN, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_draft_publish_restore(client, auth_headers):
    _access(client, auth_headers, mode="on")
    s = _state(client, auth_headers)
    doc = s["draft"]
    doc["sections"][0]["title"] = "A new title"
    doc["sections"][1]["hidden"] = True
    hidden = doc["sections"][1]["id"]
    doc["sections"].append(doc["sections"].pop(0))  # moved to the end
    r = client.put(
        f"{ADMIN}/draft", json={"revision": s["revision"], "doc": doc}, headers=auth_headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["unpublishedChanges"] is True
    assert "A new title" not in client.get(BASE).text  # a draft is not public
    assert "A new title" in client.get(f"{ADMIN}/preview", headers=auth_headers).text

    stale = client.put(
        f"{ADMIN}/draft", json={"revision": s["revision"], "doc": doc}, headers=auth_headers
    )
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "DRAFT_CHANGED")

    body = {"revision": r.json()["revision"], "note": "Better title"}
    out = client.post(f"{ADMIN}/publish", json=body, headers=auth_headers).json()
    assert out["publishedVersion"] == 2 and out["unpublishedChanges"] is False
    page = client.get(BASE).json()
    assert page["doc"]["sections"][-1]["title"] == "A new title"
    assert hidden not in [x["id"] for x in page["doc"]["sections"]]
    assert page["changelog"][0]["note"] == "Better title"

    back = client.post(f"{ADMIN}/versions/1/restore", headers=auth_headers).json()
    assert back["draft"]["sections"][1]["hidden"] is False
    assert client.get(BASE).json()["version"] == 2  # restoring changes only the draft
    assert client.post(f"{ADMIN}/versions/99/restore", headers=auth_headers).status_code == 404


def test_changes_go_live_by_themselves_as_one_version(client, auth_headers):
    _access(client, auth_headers, mode="on")

    def edit(title, **extra):
        s = _state(client, auth_headers)
        s["draft"]["sections"][0]["title"] = title
        saved = client.put(
            f"{ADMIN}/draft",
            json={"revision": s["revision"], "doc": s["draft"]},
            headers=auth_headers,
        ).json()
        body = {"revision": saved["revision"], **extra}
        return client.post(f"{ADMIN}/publish", json=body, headers=auth_headers).json()

    start = client.get(f"{BASE}/version").json()
    one = edit("First", auto=True)
    seen = client.get(f"{BASE}/version").json()
    two = edit("Second", auto=True)
    assert (one["publishedVersion"], two["publishedVersion"]) == (
        2,
        2,
    )  # close together: one version
    after = client.get(f"{BASE}/version").json()
    assert start != seen != after  # an open page notices each of them
    assert client.get(BASE).json()["doc"]["sections"][0]["title"] == "Second"

    body = {"revision": two["revision"], "note": "Ready for the talk"}
    named = client.post(f"{ADMIN}/publish", json=body, headers=auth_headers).json()
    assert named["publishedVersion"] == 2 and named["versions"][0]["note"] == "Ready for the talk"
    assert edit("Third", auto=True)["publishedVersion"] == 3  # a named version is never overwritten

    state = client.get(f"{ADMIN}/state", headers=auth_headers).json()
    assert state["publishedVersion"] == 3 and state["isOpen"] is True
    _access(client, auth_headers, mode="off")
    assert client.get(f"{BASE}/version").status_code == 403


def test_team_needs_a_photo_that_exists_and_a_real_email(client, auth_headers):
    s = _state(client, auth_headers)
    assert s["missing"]
    up = client.post(f"{ADMIN}/photos", content=_photo(), headers=auth_headers)
    assert up.status_code == 201, up.text
    member = {
        "id": "m1",
        "name": "Test Person",
        "role": "Tester",
        "org": "Test University",
        "work": "Checked the numbers",
        "email": "t@example.com",
        "photoId": up.json()["id"],
    }
    doc = {**s["draft"], "team": [member]}

    def save(doc, revision):
        return client.put(
            f"{ADMIN}/draft", json={"revision": revision, "doc": doc}, headers=auth_headers
        )

    r = save(doc, s["revision"])
    assert r.status_code == 200 and r.json()["missing"] == []
    assert r.json()["photos"][up.json()["id"]].startswith("data:image/webp;base64,")
    revision = r.json()["revision"]
    ghost = {**member, "photoId": "00000000-0000-0000-0000-000000000000"}
    assert save({**doc, "team": [ghost]}, revision).status_code == 404
    assert save({**doc, "team": [{**member, "email": "nope"}]}, revision).status_code == 422
    assert save({**doc, "team": [member, member]}, revision).status_code == 422
    kept = client.post(f"{ADMIN}/draft/built-in", headers=auth_headers).json()
    assert kept["draft"]["team"][0]["name"] == "Test Person"
    assert kept["draft"]["team"][0]["org"] == "Test University"
    assert (
        save({**doc, "team": [{**member, "org": "x" * 201}]}, kept["revision"]).status_code == 422
    )


@pytest.mark.parametrize(
    "photo", [_photo(), _photo((1600, 500), "PNG", "RGBA"), _photo((50, 50), "WEBP")]
)
def test_every_photo_becomes_the_same_square_without_camera_data(db, photo):
    saved = showcase_service.add_photo(db, photo)
    image = Image.open(BytesIO(saved.webp))
    assert (image.format, image.size) == ("WEBP", (400, 400))
    assert not image.getexif()


@pytest.mark.parametrize("raw", [b"", b"<svg onload=alert(1)>", b"GIF89a", _photo()[:300]])
def test_bad_photos_are_refused(client, auth_headers, raw):
    r = client.post(f"{ADMIN}/photos", content=raw, headers=auth_headers)
    assert (r.status_code, r.json()["error"]["code"]) == (400, "PHOTO_INVALID")


def test_large_photo_is_refused(client, auth_headers):
    raw = b"x" * (showcase_service.PHOTO_MAX_BYTES + 1)
    assert client.post(f"{ADMIN}/photos", content=raw, headers=auth_headers).status_code == 413


# --- safe text --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dirty", "clean"),
    [
        ("<p onclick=x>a<script>alert(1)</script>b</p>", "<p>ab</p>"),
        ('<a href="javascript:alert(1)">x</a>', "x"),
        ('<a href=" java\nscript:alert(1)">x</a>', "x"),
        ('<a href="//evil.example">x</a>', "x"),
        ('<a href="#team">x</a>', '<a href="#team">x</a>'),
        ("<img src=x onerror=alert(1)>hi", "hi"),
        ("<svg><p>a</p></svg><b>b", "<strong>b</strong>"),
        ("<div>one</div><div>two<br></div>", "<p>one</p><p>two<br></p>"),
        ("&lt;script&gt;", "&lt;script&gt;"),
        ("<ul><li>a<li>b</ul>", "<ul><li>a<li>b</li></li></ul>"),
        ("<style>p{}</style><h1>T</h1>", "<h3>T</h3>"),
    ],
)
def test_only_safe_tags_survive(dirty, clean):
    assert rich_text.clean(dirty) == clean
    assert rich_text.clean(clean) == clean


def test_markdown():
    html = (
        "<h3>T</h3><p>a <strong>b</strong> <a href='#x'>c</a></p><ul><li>one</li><li>two</li></ul>"
        "<table><tr><th>A</th><th>B</th></tr><tr><td>1|2</td><td><code>x</code></td></tr></table>"
    )
    text = rich_text.to_markdown(html)
    for part in (
        "### T",
        "a **b** [c](#x)",
        "- one\n- two",
        "| A | B |\n| --- | --- |\n| 1\\|2 | `x` |",
    ):
        assert part in text, text


# --- live content -------------------------------------------------------------------------


def test_built_in_page_is_complete(client, auth_headers):
    _access(client, auth_headers, mode="on")
    page = client.get(BASE).json()
    assert "{{" not in json.dumps(page["doc"]) and "not available" not in json.dumps(page["doc"])
    pitch = [s["id"] for s in page["doc"]["sections"] if s["part"] == "pitch"]
    assert set(pitch) == {
        "background", "problem", "barriers", "solution",
        "why-now", "demo", "planner", "market", "business-model", "traction",
        "competition", "advantage", "go-to-market", "team", "vision",
        "thanks",
    }  # fmt: skip
    assert all(page["live"][k] is not None for k in showcase_live.BLOCKS), [
        k for k in showcase_live.BLOCKS if page["live"][k] is None
    ]


def test_numbers_follow_the_application(client, auth_headers, monkeypatch):
    _access(client, auth_headers, mode="on")
    before = client.get(BASE + "/live").json()
    site = {"name": "Docs test", "lat": 21.5, "lon": 91.9}
    r = client.post("/api/v1/sites", json=site, headers=auth_headers)
    assert r.status_code == 201, r.text
    showcase_live.forget()
    after = client.get(BASE + "/live").json()
    assert after["counts"]["sites"] == before["counts"]["sites"] + 1
    assert after["values"]["live.sites"] == str(after["counts"]["sites"])
    paths = client.get("/openapi.json").json()["paths"]
    assert after["api"]["count"] == sum(map(len, paths.values()))


def test_the_page_does_not_claim_to_run_the_grid(client, auth_headers):
    """The demand planner is a simulation. Power flow is the government's work."""
    _access(client, auth_headers, mode="on")
    page = client.get(BASE).json()
    text = json.dumps([page["doc"], page["live"]["features"], page["live"]["agents"]]).lower()
    for claim in ("we control the", "we run the grid", "we have cut", "real-time control"):
        assert claim not in text, claim
    for s in page["doc"]["sections"]:
        if s["id"] in ("planner", "planner-scope", "planner-wind", "planner-safety"):
            assert "simulat" in (s["lead"] + s["body"]).lower(), s["id"]
    slide = next(s for s in page["doc"]["sections"] if s["id"] == "planner")
    assert "government decides" in slide["lead"].lower()
    assert any("simulation" in f["name"] for f in page["live"]["features"]["features"])


def test_a_broken_block_does_not_close_the_page(client, auth_headers, monkeypatch):
    _access(client, auth_headers, mode="on")

    def broken(app, db):
        raise RuntimeError("no")

    monkeypatch.setitem(showcase_live.BLOCKS, "counts", broken)
    showcase_live.forget()
    r = client.get(BASE)
    assert r.status_code == 200 and r.json()["live"]["counts"] is None


def test_page_shows_no_private_data(client, auth_headers, admin_user):
    _access(client, auth_headers, mode="on")
    assert admin_user.email not in client.get(BASE).text


def test_views_are_counted_without_the_preview(client, auth_headers, db):
    _access(client, auth_headers, mode="on")
    client.get(f"{ADMIN}/preview", headers=auth_headers)
    client.get(BASE)
    client.get(BASE)
    assert [v.views for v in db.query(ShowcaseView)] == [2]


def test_markdown_export(client, auth_headers):
    _access(client, auth_headers, mode="on")
    r = client.get(BASE + "/export.md")
    assert r.status_code == 200
    assert r.text.startswith("# Aeolus AI")
    assert (
        "```mermaid" in r.text and "| `/api/v1/site-design/try` |" in r.text and "{{" not in r.text
    )


def test_the_41_percent_can_be_followed_step_by_step(client, auth_headers):
    """Cox's Bazar: the plan, the log and every step between them, as the page prints them."""
    plan, made = wind_facts.plant(), wind_facts.measured()
    mean = made["mwh"] / made["hours"]
    assert round(mean, 2) == made["meanMw"] and made["hours"] == 24 * made["days"]
    assert round(mean * 8760 / 1000, 1) == made["gwhPerYear"]
    less = round(100 * (1 - made["gwhPerYear"] / plan["expectedGwhPerYear"]))

    _access(client, auth_headers, mode="on")
    sections = {s["id"]: s for s in client.get(BASE).json()["doc"]["sections"]}
    assert (
        "Cox's Bazar" in sections["problem"]["title"]
        and f"{less} %" in sections["problem"]["title"]
    )
    steps = sections["plant-gap"]["body"]
    for part in (f"{made['mwh']:,}", f"{made['hours']:,}", f"= {less} %", plan["url"], "powergrid"):
        assert part in steps, part
    for place in ("problem", "proof-map", "impact", "evidence", "claims-check", "matrix-texts"):
        assert '"#plant-gap"' in sections[place]["body"], place


def test_a_hidden_team_section_hides_emails_and_photos_too():
    person = {"id": "a", "name": "Ann", "role": "Lead", "email": "a@b.co", "photoId": "x"}
    person |= {"org": "Uni", "work": "All"}
    section = {"id": "t", "title": "T", "lead": "", "body": "", "diagram": "", "visual": "team"}
    doc = {"tagline": "", "team": [person], "sections": [section | {"hidden": False}]}
    assert showcase_service.public_doc(doc, {})["team"] == [person]
    doc["sections"][0]["hidden"] = True
    shown = showcase_service.public_doc(doc, {})["team"][0]
    assert shown["name"] == "Ann" and not any(shown[k] for k in ("email", "photoId", "org", "work"))


def test_a_number_that_cannot_be_written_breaks_its_block_and_not_the_page():
    blocks = {"mcp": {"count": 3, "servers": [1]}, "grid": {"year": None}}
    values = showcase_live._safe_values(blocks)
    assert values["live.mcpTools"] == "3" and blocks["grid"] is None
