"""Link Bloom accounts to Neon Auth (managed Better Auth) users.

Revision ID: 0006
Revises: 0005
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006"
down_revision: Union[str, Sequence[str], None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("neon_auth_id", sa.String(length=255), nullable=True))
        batch.create_index("ix_users_neon_auth_id", ["neon_auth_id"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_index("ix_users_neon_auth_id")
        batch.drop_column("neon_auth_id")
