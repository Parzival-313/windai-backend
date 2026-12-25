"""Sites and their turbines (design §7).

PostGIS `geography(Point, 4326)`: one column holds a point on the round Earth.
`4326` is the SRID of WGS84, the GPS coordinate system; "geography" (not "geometry") means
PostGIS measures in metres on the Earth's surface. Under the hood the value is a small
binary blob (WKB), always **longitude first**: `POINT(92.0053 21.4347)`. In Go/pgx you would
typically store two float8 columns instead; this keeps lat/lon together and lets later steps
use spatial SQL (`ST_DWithin`, `ST_Intersects`) backed by a GIST index.

`outside` is not stored: it is recomputed from the centre and radius (design §7).
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from geoalchemy2 import Geography, WKBElement
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

SITE_ORIGINS = ("user", "seed", "assistant")


def _now() -> datetime:
    return datetime.now(UTC)


def _point() -> Geography:
    return Geography(geometry_type="POINT", srid=4326, spatial_index=True)


class Site(Base):
    __tablename__ = "sites"
    __table_args__ = (
        # Sanity checks only. The product limits (500–6000 m, 1–80 turbines) are
        # placeholders and live in app/schemas/sites.py, so changing them needs no migration.
        CheckConstraint("radius_m > 0", name="radius_positive"),
        CheckConstraint("turbine_count >= 1", name="count_positive"),
        CheckConstraint("layout_dir_deg >= 0 AND layout_dir_deg < 360", name="layout_dir_range"),
        CheckConstraint(f"origin IN {SITE_ORIGINS!r}", name="origin_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(48))
    center: Mapped[WKBElement] = mapped_column(_point())
    radius_m: Mapped[int]
    turbine_count: Mapped[int]  # requested; layout_info["placed"] is how many fit
    turbine_class_id: Mapped[str] = mapped_column(
        ForeignKey("turbine_classes.id", ondelete="RESTRICT"), index=True
    )
    layout_dir_deg: Mapped[int]  # wind-from direction the rows face, 0 = N, clockwise
    layout_aligned: Mapped[bool] = mapped_column(default=False, server_default=false())
    color: Mapped[str] = mapped_column(String(7))  # "#36cfc0"
    layout_info: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Who made the site: "user" (the app), "seed" (the CLI's Bangladesh demo sites) or
    # "assistant" (an AI design action). The assistant never edits or deletes "user"/"seed"
    # sites; it may only delete its own, and only after the user applies a proposal.
    origin: Mapped[str] = mapped_column(String(16), default="user", server_default="user")
    # Ids of the sites an assistant site was derived from (variant: one, merge: several).
    derived_from: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    ai_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, server_default=func.now()
    )

    # Like a Go `[]Turbine` field that the ORM loads for you. `delete-orphan`: removing a
    # turbine from this list deletes its row; the DB's ON DELETE CASCADE handles site deletes.
    turbines: Mapped[list["Turbine"]] = relationship(
        back_populates="site",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Turbine.label",
    )


class Turbine(Base):
    __tablename__ = "turbines"
    __table_args__ = (UniqueConstraint("site_id", "label"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    site_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sites.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(8))  # "T01"; the API calls this `id`
    position: Mapped[WKBElement] = mapped_column(_point())
    manual: Mapped[bool] = mapped_column(default=False, server_default=false())

    site: Mapped[Site] = relationship(back_populates="turbines")
