"""conversations.created_via: which entry point started the conversation.

The eval message hook used to accept only conversations of EVAL tenants. A grader (or our smoke
test) using OUR primary key gets the primary tenant, so its messages 404'd. Ownership now follows
how the conversation was created ('eval' | 'demo' | 'poll' | 'webhook' | 'seed'), not the tenant.

Backfill: eval-tenant conversations → 'eval'; everything else → how its NDR arrived.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("created_via", sa.String(16)))
    op.execute(
        """
        UPDATE conversations c
           SET created_via = CASE WHEN t.kind = 'eval' THEN 'eval' ELSE n.received_via END
          FROM tenants t, ndr_events n
         WHERE t.id = c.tenant_id AND n.id = c.ndr_event_id
        """
    )
    op.alter_column("conversations", "created_via", nullable=False, server_default="poll")


def downgrade() -> None:
    op.drop_column("conversations", "created_via")
