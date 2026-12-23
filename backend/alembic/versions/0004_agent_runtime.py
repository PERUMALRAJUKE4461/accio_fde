"""Agent runtime (M4B): conversations.collected_enc (encrypted agent state), messages.seq (order).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("collected_enc", sa.Text))
    op.add_column("messages", sa.Column("seq", sa.BigInteger, sa.Identity(), nullable=False))
    op.create_index("ix_messages_conversation_seq", "messages", ["conversation_id", "seq"])


def downgrade() -> None:
    op.drop_index("ix_messages_conversation_seq", table_name="messages")
    op.drop_column("messages", "seq")
    op.drop_column("conversations", "collected_enc")
