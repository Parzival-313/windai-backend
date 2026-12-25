"""user roles, and the /docs showcase: settings with the draft, published versions, photos, views

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-25 02:00:00

The oldest user is the admin made by `create-admin`, so it becomes super_admin.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("role", sa.String(length=16), server_default="user", nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_users_role_valid"), "users", "role IN ('user', 'admin', 'super_admin')"
    )
    op.execute(
        "UPDATE users SET role = 'super_admin' "
        "WHERE id = (SELECT id FROM users ORDER BY created_at LIMIT 1)"
    )
    op.create_table(
        "showcase_settings",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("draft", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("published_number", sa.Integer(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_showcase_settings_single_row")),
        sa.CheckConstraint(
            "mode IN ('on', 'off', 'scheduled')", name=op.f("ck_showcase_settings_mode_valid")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_showcase_settings")),
    )
    op.create_table(
        "showcase_versions",
        sa.Column("number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("doc", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("number", name=op.f("pk_showcase_versions")),
    )
    op.create_table(
        "showcase_photos",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("webp", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_showcase_photos")),
    )
    op.create_table(
        "showcase_views",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("views", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_showcase_views")),
    )


def downgrade() -> None:
    op.drop_table("showcase_views")
    op.drop_table("showcase_photos")
    op.drop_table("showcase_versions")
    op.drop_table("showcase_settings")
    op.drop_constraint(op.f("ck_users_role_valid"), "users", type_="check")
    op.drop_column("users", "role")
