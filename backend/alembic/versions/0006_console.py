"""Ops console (M6): messages.template_id (which template the agent used) and messages.author
(operator name on operator messages).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("template_id", sa.String(40)))
    op.add_column("messages", sa.Column("author", sa.String(40)))
    # The console list sorts by updated_at desc (keyset pagination) and polls updated_since.
    op.create_index("ix_conversations_updated", "conversations", ["updated_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_conversations_updated", table_name="conversations")
    op.drop_column("messages", "author")
    op.drop_column("messages", "template_id")
