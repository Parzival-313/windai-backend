"""enable pgvector and add doc_chunks table

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10 01:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "doc_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(length=128), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "chunk_index >= 0",
            name=op.f("ck_doc_chunks_chunk_index_non_negative"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_doc_chunks")),
        sa.UniqueConstraint("source", "chunk_index", name=op.f("uq_doc_chunks_source_chunk_index")),
    )
    op.create_index(op.f("ix_doc_chunks_source"), "doc_chunks", ["source"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_doc_chunks_source"), table_name="doc_chunks")
    op.drop_table("doc_chunks")
