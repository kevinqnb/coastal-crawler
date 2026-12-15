"""drop paper_representations table

Revision ID: 9f3a1c7e5b02
Revises: c3d4e5f6a7b8
Create Date: 2026-12-15

The `repr` (RepresentationLM term-embedding) stage was removed from the
codebase, along with its on-disk shards. Its queue table is dropped here.
The downgrade recreates the empty table with the same schema as
c3d4e5f6a7b8; rows are not restored.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "9f3a1c7e5b02"
down_revision: Union[str, None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_paper_representations_run_status", table_name="paper_representations")
    op.drop_table("paper_representations")


def downgrade() -> None:
    op.create_table(
        "paper_representations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("paper_id", sa.Integer(), sa.ForeignKey("papers.id"), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("n_occurrences", sa.Integer(), nullable=True),
        sa.Column("shard_path", sa.Text(), nullable=True),
        sa.Column("model_name", sa.String(), nullable=False),
        sa.Column("terms_hash", sa.String(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("paper_id", "run_id", name="uq_paper_representations_paper_run"),
    )
    op.create_index(
        "ix_paper_representations_run_status", "paper_representations", ["run_id", "status"]
    )
