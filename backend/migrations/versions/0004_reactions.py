"""Persist reactions for chat and shared Bloom content.

Revision ID: 0004
Revises: 0003
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "reactions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("target_type", sa.String(length=12), nullable=False),
        sa.Column("target_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("emoji", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("target_type", "target_id", "user_id", "emoji", name="uq_reaction_target_user_emoji"),
    )
    op.create_index("ix_reactions_target", "reactions", ["target_type", "target_id"], unique=False)
    op.create_index("ix_reactions_user_id", "reactions", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_reactions_user_id", table_name="reactions")
    op.drop_index("ix_reactions_target", table_name="reactions")
    op.drop_table("reactions")
