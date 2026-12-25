"""The /docs showcase: who may see it and when, the draft, published versions, photos, export.

The public only ever gets a *published* version, and only while the page is open. Times are
stored in UTC; the default window is given in Bangladesh time.
"""

import base64
import json
import re
import uuid
from datetime import UTC, datetime, timedelta, timezone
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.errors import AppError, ConflictError, ForbiddenError, NotFoundError
from app.models.showcase import ShowcasePhoto, ShowcaseSettings, ShowcaseVersion, ShowcaseView
from app.schemas.showcase import AccessIn, AccessOut, ShowcaseDoc
from app.services import rich_text

DHAKA = timezone(timedelta(hours=6), "Asia/Dhaka")  # no summer time
DEFAULT_DOC = Path(__file__).resolve().parents[1] / "data" / "showcase_default.json"
PHOTO_SIDE = 400
PHOTO_MAX_BYTES = 8 * 1024 * 1024
PHOTO_MAX_PIXELS = 50_000_000
AUTO_NOTE = "Edited in the admin panel"
AUTO_MERGE = timedelta(minutes=30)
_TOKEN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
_PARTS = {
    "pitch": "YC-STYLE PITCH DECK",
    "product": "Product",
    "technical": "Technical documentation",
    "proof": "Proof",
}


def _now() -> datetime:
    return datetime.now(UTC)


# --- access -------------------------------------------------------------------------


def default_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """10 June 00:00 to 14 June 23:59, Bangladesh time: this year's, or next year's once over."""
    today = (now or _now()).astimezone(DHAKA)
    year = today.year
    if today >= datetime(year, 6, 15, tzinfo=DHAKA):
        year += 1
    return (
        datetime(year, 6, 10, tzinfo=DHAKA).astimezone(UTC),
        datetime(year, 6, 14, 23, 59, tzinfo=DHAKA).astimezone(UTC),
    )


def is_open(row: ShowcaseSettings, now: datetime | None = None) -> bool:
    if row.mode != "scheduled":
        return row.mode == "on"
    if row.starts_at is None or row.ends_at is None:
        return False
    # The last minute belongs to the window: "until 23:59" closes at midnight.
    return row.starts_at <= (now or _now()) < row.ends_at + timedelta(minutes=1)


def access_out(row: ShowcaseSettings) -> AccessOut:
    return AccessOut(
        mode=row.mode, is_open=is_open(row), starts_at=row.starts_at, ends_at=row.ends_at
    )


def set_access(db: Session, body: AccessIn) -> ShowcaseSettings:
    starts, ends = body.starts_at, body.ends_at
    if body.duration_hours is not None:
        starts = starts or _now()
        ends = starts + timedelta(hours=body.duration_hours)
    row = settings_row(db, lock=True)
    if body.mode == "scheduled":
        starts, ends = starts or row.starts_at, ends or row.ends_at
        if starts is None or ends is None:
            raise AppError("A schedule needs a start and an end.", code="WINDOW_INCOMPLETE")
    if starts and ends and ends <= starts:
        raise AppError("The end must be after the start.", code="WINDOW_INVALID")
    row.mode = body.mode
    if starts and ends:
        row.starts_at, row.ends_at = starts, ends
    db.commit()
    return row


def require_open(db: Session) -> ShowcaseSettings:
    row = settings_row(db)
    if not is_open(row) or row.published_number is None:
        upcoming = row.mode == "scheduled" and row.starts_at and row.starts_at > _now()
        raise ForbiddenError(
            "This page is not available right now.",
            code="SHOWCASE_CLOSED",
            details={"opensAt": row.starts_at.isoformat()} if upcoming else {},
        )
    return row


# --- draft and versions ----------------------------------------------------------------


def default_doc() -> dict[str, Any]:
    raw = json.loads(DEFAULT_DOC.read_text(encoding="utf-8"))
    return ShowcaseDoc.model_validate(raw).model_dump(mode="json", by_alias=True)


def settings_row(db: Session, *, lock: bool = False) -> ShowcaseSettings:
    query = select(ShowcaseSettings).where(ShowcaseSettings.id == 1)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is not None:
        return row
    # First use: the built-in text becomes version 1. Two first visitors at once are fine.
    doc = default_doc()
    starts, ends = default_window()
    db.execute(
        insert(ShowcaseVersion)
        .values(number=1, doc=doc, note="First version")
        .on_conflict_do_nothing()
    )
    db.execute(
        insert(ShowcaseSettings)
        .values(
            id=1,
            mode="scheduled",
            starts_at=starts,
            ends_at=ends,
            draft=doc,
            revision=1,
            published_number=1,
        )  # fmt: skip
        .on_conflict_do_nothing()
    )
    db.commit()
    return db.scalar(query.with_for_update() if lock else query)  # type: ignore[return-value]


def _expect(row: ShowcaseSettings, revision: int) -> None:
    if row.revision != revision:
        raise ConflictError(
            "Someone saved a newer draft. Reload it before saving again.",
            code="DRAFT_CHANGED",
            details={"revision": row.revision},
        )


def save_draft(db: Session, revision: int, doc: ShowcaseDoc) -> ShowcaseSettings:
    row = settings_row(db, lock=True)
    _expect(row, revision)
    wanted = {m.photo_id for m in doc.team if m.photo_id}
    known = set(db.scalars(select(ShowcasePhoto.id).where(ShowcasePhoto.id.in_(wanted))))
    if wanted - known:
        raise NotFoundError("A team photo no longer exists.", code="PHOTO_NOT_FOUND")
    row.draft = doc.model_dump(mode="json", by_alias=True)
    row.revision += 1
    db.commit()
    return row


def replace_draft(db: Session, doc: dict[str, Any]) -> ShowcaseSettings:
    row = settings_row(db, lock=True)
    row.draft = doc
    row.revision += 1
    db.commit()
    return row


def published(db: Session, row: ShowcaseSettings) -> ShowcaseVersion | None:
    return db.get(ShowcaseVersion, row.published_number) if row.published_number else None


def publish(db: Session, revision: int, note: str, *, auto: bool = False) -> ShowcaseSettings:
    """Make the draft public. With `auto`, edits made close together stay one version."""
    row = settings_row(db, lock=True)
    _expect(row, revision)
    live = published(db, row)
    if live is not None and live.note == AUTO_NOTE:
        if auto and _now() - live.created_at < AUTO_MERGE:
            if live.doc != row.draft:
                live.doc, live.created_at = row.draft, _now()
                db.commit()
            return row
        if not auto and live.doc == row.draft:  # a person names what is already public
            live.note = note.strip() or "Updated the page"
            db.commit()
            return row
    if auto:
        if live is not None and live.doc == row.draft:
            return row
        note = AUTO_NOTE
    number = (db.scalar(select(func.max(ShowcaseVersion.number))) or 0) + 1
    db.add(ShowcaseVersion(number=number, doc=row.draft, note=note.strip() or "Updated the page"))
    row.published_number = number
    db.commit()
    return row


def version(db: Session, number: int) -> ShowcaseVersion:
    found = db.get(ShowcaseVersion, number)
    if found is None:
        raise NotFoundError("That version does not exist.", code="VERSION_NOT_FOUND")
    return found


def versions(db: Session, limit: int = 50) -> list[ShowcaseVersion]:
    return list(
        db.scalars(select(ShowcaseVersion).order_by(ShowcaseVersion.number.desc()).limit(limit))
    )


def missing(doc: dict[str, Any]) -> list[str]:
    """What a visitor would notice is not filled in yet."""
    out = []
    if not doc["team"]:
        out.append("Add your team: name, role, email and photo of each member.")
    for m in doc["team"]:
        gaps = [
            w for w, k in (("photo", "photoId"), ("role", "role"), ("email", "email")) if not m[k]
        ]
        if gaps:
            out.append(f"{m['name']}: no {', '.join(gaps)} yet.")
    return out


# --- photos ----------------------------------------------------------------------------


def add_photo(db: Session, raw: bytes) -> ShowcasePhoto:
    """Any photo becomes the same square WebP. Location and camera data are not kept."""
    if len(raw) > PHOTO_MAX_BYTES:
        raise AppError("The photo is larger than 8 MB.", code="PHOTO_TOO_LARGE", status_code=413)
    try:
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > PHOTO_MAX_PIXELS:
                raise AppError("The photo has too many pixels.", code="PHOTO_TOO_LARGE")
            upright = ImageOps.exif_transpose(image).convert("RGBA")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise AppError("Use a JPG, PNG or WebP photo.", code="PHOTO_INVALID") from exc
    # Faces sit above the middle of a portrait photo.
    square = ImageOps.fit(
        upright, (PHOTO_SIDE, PHOTO_SIDE), Image.Resampling.LANCZOS, centering=(0.5, 0.3)
    )
    flat = Image.new("RGB", square.size, "#dfe6ea")
    flat.paste(square, mask=square.getchannel("A"))
    buffer = BytesIO()
    flat.save(buffer, "WEBP", quality=84)
    photo = ShowcasePhoto(id=uuid.uuid4(), webp=buffer.getvalue())
    db.add(photo)
    db.commit()
    return photo


def data_url(photo: ShowcasePhoto) -> str:
    return "data:image/webp;base64," + base64.b64encode(photo.webp).decode()


def photos_of(db: Session, doc: dict[str, Any]) -> dict[str, str]:
    ids = [uuid.UUID(m["photoId"]) for m in doc["team"] if m.get("photoId")]
    if not ids:
        return {}
    return {
        str(p.id): data_url(p)
        for p in db.scalars(select(ShowcasePhoto).where(ShowcasePhoto.id.in_(ids)))
    }


# --- what a visitor gets ------------------------------------------------------------------


def fill(text: str, values: dict[str, str], *, html: bool = False) -> str:
    """Replace {{name}} by the live value, so numbers in the text cannot go out of date."""

    def value(m: re.Match[str]) -> str:
        found = values.get(m.group(1), "not available")
        return escape(found) if html else found

    return _TOKEN.sub(value, text)


def _shows_team(sections: list[dict[str, Any]]) -> bool:
    return any(s["visual"] in ("team", "pitch-thanks") for s in sections if not s["hidden"])


def public_doc(doc: dict[str, Any], values: dict[str, str]) -> dict[str, Any]:
    sections = [
        {
            **s,
            "title": fill(s["title"], values),
            "lead": fill(s["lead"], values),
            "body": fill(s["body"], values, html=True),
            "diagram": fill(s["diagram"], values),
        }
        for s in doc["sections"]
        if not s["hidden"]
    ]
    team = doc["team"]
    if not _shows_team(sections):  # the cover still needs the names, nobody needs the rest
        team = [m | {"email": "", "photoId": None, "org": "", "work": ""} for m in team]
    return {**doc, "tagline": fill(doc["tagline"], values), "sections": sections, "team": team}


def count_view(db: Session) -> None:
    today = _now().astimezone(DHAKA).date()
    db.execute(
        insert(ShowcaseView)
        .values(day=today, views=1)
        .on_conflict_do_update(index_elements=["day"], set_={"views": ShowcaseView.views + 1})
    )
    db.commit()


def _md_table(head: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(r) + " |" for r in [head, ["---"] * len(head), *rows]]
    return ["", *lines]


def _md_live(name: str | None, live: dict[str, Any]) -> list[str]:
    """The live tables of the page, as they were at the moment of the export."""
    block = live.get(name or "")
    if not block:
        return []
    if name == "features":
        return _md_table(
            ["Feature", "Group", "Status"],
            [[f["name"], f["group"], f["status"]] for f in block["features"]],
        )
    if name == "api":
        return _md_table(
            ["Method", "Path", "What it does"],
            [[e["method"], f"`{e['path']}`", e["summary"]] for e in block["endpoints"]],
        )
    if name == "agents":
        return _md_table(
            ["Agent", "What it handles"], [[a["name"], a["does"]] for a in block["agents"]]
        )
    return []


def markdown(
    doc: dict[str, Any], live: dict[str, Any], *, version_number: int | None, now: datetime
) -> str:
    stamp = now.astimezone(DHAKA).strftime("%d %B %Y, %H:%M")
    lines = [
        f"# {doc['title']}",
        "",
        doc["tagline"],
        "",
        f"Version {version_number}. Exported {stamp}, Bangladesh time.",
    ]
    for part, name in _PARTS.items():
        chosen = [s for s in doc["sections"] if s["part"] == part]
        if chosen:
            lines += ["", f"# {name}"]
        for number, s in enumerate(chosen, 1):
            name = f"{number} {s['label']}: " if s.get("label") else ""
            lines += ["", f"## {name}{s['title']}"]
            if s["lead"]:
                lines += ["", f"**{s['lead']}**"]
            if s["body"]:
                lines += ["", rich_text.to_markdown(s["body"])]
            if s["diagram"]:
                lines += ["", "```mermaid", s["diagram"].strip(), "```"]
            lines += _md_live(s["visual"], live)
            if s["visual"] == "team":
                lines += [
                    "- "
                    + ", ".join(
                        x
                        for x in (
                            f"**{m['name']}**",
                            m["role"],
                            m.get("org"),
                            m.get("work"),
                            m["email"],
                        )
                        if x
                    )
                    for m in doc["team"]
                ]
    return "\n".join(lines).strip() + "\n"
