"""conversations.tms_calls: TMS requests spent per conversation (rate-limit budget metric).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("tms_calls", sa.Integer, nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("conversations", "tms_calls")
