"""the operators' decision log of the demand planner: rows can be added, not changed or deleted

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-25 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "plan_decisions",
        sa.Column("number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=True),
        sa.Column("plan_id", sa.String(length=16), nullable=True),
        sa.Column("detail", sa.String(length=200), nullable=True),
        sa.Column("seal", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected', 'data_checked', 'stopped', 'started')",
            name=op.f("ck_plan_decisions_decision_valid"),
        ),
        sa.PrimaryKeyConstraint("number", name=op.f("pk_plan_decisions")),
    )
    op.execute(
        "CREATE FUNCTION plan_decisions_only_grow() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'the decision log can only grow'; END $$"
    )
    op.execute(
        "CREATE TRIGGER plan_decisions_only_grow BEFORE UPDATE OR DELETE ON plan_decisions "
        "FOR EACH ROW EXECUTE FUNCTION plan_decisions_only_grow()"
    )


def downgrade() -> None:
    op.drop_table("plan_decisions")
    op.execute("DROP FUNCTION plan_decisions_only_grow()")
