"""Persist account profile details and avatar references.

Revision ID: 0005
Revises: 0004
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("bio", sa.Text(), nullable=False, server_default=""))
        batch.add_column(sa.Column("favorite_word", sa.String(length=24), nullable=False, server_default=""))
        batch.add_column(sa.Column("avatar_recipe", sa.JSON(), nullable=True))
        batch.add_column(
            sa.Column(
                "avatar_media_id",
                sa.Integer(),
                sa.ForeignKey("media.id", name="fk_users_avatar_media_id_media", ondelete="SET NULL"),
                nullable=True,
            )
        )
        batch.add_column(
            sa.Column("profile_visibility", sa.String(length=12), nullable=False, server_default="everyone")
        )
        batch.add_column(sa.Column("allow_dm_from", sa.String(length=12), nullable=False, server_default="everyone"))
        batch.add_column(sa.Column("discoverable", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("show_online", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_column("show_online")
        batch.drop_column("discoverable")
        batch.drop_column("allow_dm_from")
        batch.drop_column("profile_visibility")
        batch.drop_column("avatar_media_id")
        batch.drop_column("avatar_recipe")
        batch.drop_column("favorite_word")
        batch.drop_column("bio")
