"""initial empty migration (Module 0): establishes the alembic_version baseline.

Tables arrive in M3/M5 (PLAN.md §4).

Revision ID: 0001
Revises:
Create Date: 2026-12-21
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
