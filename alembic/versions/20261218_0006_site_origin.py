"""site origin (user / seed / assistant), derived_from and ai_note

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-18 02:00:00

Existing sites become "user", except the CLI's Bangladesh demo sites (matched by their seed
names), which become "seed". The assistant never edits or deletes either kind.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED_NAMES = (
    "Bay of Bengal North",
    "Chittagong Coast",
    "Cox's Bazar",
    "Feni Coastal",
    "Hatiya Island",
    "Kutubdia Island",
    "Sandwip Offshore",
    "Sirajganj",
    "St. Martin's Island",
    "Teknaf",
)


def upgrade() -> None:
    op.add_column(
        "sites",
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
    )
    op.add_column(
        "sites",
        sa.Column("derived_from", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("sites", sa.Column("ai_note", sa.String(length=500), nullable=True))
    op.create_check_constraint(
        op.f("ck_sites_origin_valid"),
        "sites",
        "origin IN ('user', 'seed', 'assistant')",
    )
    op.execute(
        sa.text("UPDATE sites SET origin = 'seed' WHERE name IN :names").bindparams(
            sa.bindparam("names", value=SEED_NAMES, expanding=True)
        )
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_sites_origin_valid"), "sites", type_="check")
    op.drop_column("sites", "ai_note")
    op.drop_column("sites", "derived_from")
    op.drop_column("sites", "origin")
