"""`/api/v1/showcase` - the content behind the public /docs page, and its admin panel.

Public routes answer 403 SHOWCASE_CLOSED while the page is off or outside its dates, so a closed
page has no content to find anywhere. (The name is not `docs`: that is the document search.)
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import AdminUser, DbSession
from app.core.rate_limit import limiter
from app.models.showcase import ShowcaseSettings
from app.schemas.showcase import (
    AccessIn,
    AccessOut,
    AdminOut,
    AdminStateOut,
    DraftIn,
    LiveVersionOut,
    PhotoOut,
    PublishIn,
    ShowcaseOut,
    VersionOut,
)
from app.services import showcase_live, showcase_service

router = APIRouter(prefix="/showcase", tags=["docs page"])
admin = APIRouter(prefix="/showcase/admin", tags=["docs page admin"])

_403 = {403: {"description": "The page is closed (SHOWCASE_CLOSED)"}}
_admin = {
    401: {"description": "Not authenticated / invalid token"},
    403: {"description": "Not an admin (ADMIN_ONLY)"},
}
_409 = {409: {"description": "The draft was changed by someone else (DRAFT_CHANGED)"}}


def _version(v: Any) -> VersionOut:
    return VersionOut(number=v.number, note=v.note, created_at=v.created_at)


def _page(
    db: Session, request: Request, row: ShowcaseSettings, doc: dict[str, Any], *, preview: bool
) -> ShowcaseOut:
    live = showcase_live.collect(request.app, db)
    published = showcase_service.version(db, row.published_number) if row.published_number else None
    public = showcase_service.public_doc(doc, live["values"])
    return ShowcaseOut(
        doc=public,
        live=live,
        access=showcase_service.access_out(row),
        version=row.published_number,
        published_at=published.created_at if published else None,
        photos=showcase_service.photos_of(db, public),
        changelog=[_version(v) for v in showcase_service.versions(db, 20)],
        preview=preview,
    )


@router.get("", response_model=ShowcaseOut, summary="The published page (no auth)", responses=_403)
@limiter.limit("240/minute")
def page(request: Request, response: Response, db: DbSession) -> ShowcaseOut:
    row = showcase_service.require_open(db)
    doc = showcase_service.version(db, row.published_number or 0).doc
    out = _page(db, request, row, doc, preview=False)
    showcase_service.count_view(db)
    response.headers["Cache-Control"] = "no-store"
    return out


@router.get(
    "/version",
    response_model=LiveVersionOut,
    summary="Which version is public, so an open page can follow it (no auth)",
    responses=_403,
)
@limiter.limit("600/minute")
def live_version(request: Request, response: Response, db: DbSession) -> LiveVersionOut:
    row = showcase_service.require_open(db)
    now = showcase_service.published(db, row)
    response.headers["Cache-Control"] = "no-store"
    return LiveVersionOut(
        version=row.published_number, published_at=now.created_at if now else None
    )


@router.get(
    "/live", summary="Only the live numbers, to refresh an open page (no auth)", responses=_403
)
@limiter.limit("240/minute")
def live(request: Request, response: Response, db: DbSession) -> dict[str, Any]:
    row = showcase_service.require_open(db)
    response.headers["Cache-Control"] = "no-store"
    return {**showcase_live.collect(request.app, db), "publishedVersion": row.published_number}


@router.get("/export.md", summary="The page as Markdown (no auth)", responses=_403)
@limiter.limit("30/minute")
def export(request: Request, db: DbSession) -> Response:
    row = showcase_service.require_open(db)
    doc = showcase_service.version(db, row.published_number or 0).doc
    live = showcase_live.collect(request.app, db)
    text = showcase_service.markdown(
        showcase_service.public_doc(doc, live["values"]),
        live,
        version_number=row.published_number,
        now=datetime.now(UTC),
    )
    return Response(
        text,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="aeolus-docs.md"',
            "Cache-Control": "no-store",
        },
    )


# --- admin ------------------------------------------------------------------------------


def _admin_out(db: Session, request: Request, row: ShowcaseSettings) -> AdminOut:
    versions = showcase_service.versions(db)
    published = next((v for v in versions if v.number == row.published_number), None)
    return AdminOut(
        access=showcase_service.access_out(row),
        draft=row.draft,
        revision=row.revision,
        published_version=row.published_number,
        published_at=published.created_at if published else None,
        unpublished_changes=published is None or published.doc != row.draft,
        versions=[_version(v) for v in versions],
        photos=showcase_service.photos_of(db, row.draft),
        values=showcase_live.collect(request.app, db)["values"],
        missing=showcase_service.missing(row.draft),
    )


@admin.get("", response_model=AdminOut, summary="Draft, access and versions", responses=_admin)
def admin_state(request: Request, user: AdminUser, db: DbSession) -> AdminOut:
    return _admin_out(db, request, showcase_service.settings_row(db))


@admin.get(
    "/state",
    response_model=AdminStateOut,
    summary="Has the draft, the public version or the access changed?",
    responses=_admin,
)
def admin_look(user: AdminUser, db: DbSession) -> AdminStateOut:
    row = showcase_service.settings_row(db)
    now = showcase_service.published(db, row)
    return AdminStateOut(
        revision=row.revision,
        published_version=row.published_number,
        published_at=now.created_at if now else None,
        mode=row.mode,
        is_open=showcase_service.is_open(row),
    )


@admin.get("/preview", response_model=ShowcaseOut, summary="The draft as a page", responses=_admin)
def preview(request: Request, user: AdminUser, db: DbSession) -> ShowcaseOut:
    row = showcase_service.settings_row(db)
    return _page(db, request, row, row.draft, preview=True)


@admin.put(
    "/access",
    response_model=AccessOut,
    summary="Switch on, off, or set the dates",
    responses={**_admin, 400: {"description": "WINDOW_INCOMPLETE or WINDOW_INVALID"}},
)
def set_access(body: AccessIn, user: AdminUser, db: DbSession) -> AccessOut:
    return showcase_service.access_out(showcase_service.set_access(db, body))


@admin.put(
    "/draft", response_model=AdminOut, summary="Save the draft", responses={**_admin, **_409}
)
def save_draft(body: DraftIn, request: Request, user: AdminUser, db: DbSession) -> AdminOut:
    return _admin_out(db, request, showcase_service.save_draft(db, body.revision, body.doc))


@admin.post(
    "/publish", response_model=AdminOut, summary="Publish the draft", responses={**_admin, **_409}
)
def publish(body: PublishIn, request: Request, user: AdminUser, db: DbSession) -> AdminOut:
    return _admin_out(
        db, request, showcase_service.publish(db, body.revision, body.note, auto=body.auto)
    )


@admin.post(
    "/versions/{number}/restore",
    response_model=AdminOut,
    summary="Copy an old version into the draft",
    responses={**_admin, 404: {"description": "VERSION_NOT_FOUND"}},
)
def restore(number: int, request: Request, user: AdminUser, db: DbSession) -> AdminOut:
    old = showcase_service.version(db, number)
    return _admin_out(db, request, showcase_service.replace_draft(db, old.doc))


@admin.post(
    "/draft/built-in", response_model=AdminOut, summary="Start again from the built-in text",
    responses=_admin,
)  # fmt: skip
def built_in(request: Request, user: AdminUser, db: DbSession) -> AdminOut:
    row = showcase_service.settings_row(db)
    doc = {**showcase_service.default_doc(), "team": row.draft["team"]}  # the team stays
    doc["teamName"] = row.draft["teamName"]
    return _admin_out(db, request, showcase_service.replace_draft(db, doc))


@admin.post(
    "/photos",
    response_model=PhotoOut,
    status_code=201,
    summary="Upload a team photo (raw JPG, PNG or WebP bytes); it is cropped to a square",
    responses={
        **_admin,
        400: {"description": "PHOTO_INVALID"},
        413: {"description": "PHOTO_TOO_LARGE"},
    },
)
async def add_photo(request: Request, user: AdminUser, db: DbSession) -> PhotoOut:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > showcase_service.PHOTO_MAX_BYTES:
            break  # add_photo refuses it with a clear message
    photo = showcase_service.add_photo(db, bytes(raw))
    return PhotoOut(id=photo.id, data_url=showcase_service.data_url(photo))
