"""Write-back vocabulary shared by the outbox, executor, retry job and (later) the M4B shell."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

# Re-exported, not redefined: the DB models already validate these strings (one source of truth).
from app.models import WriteAction, WriteStatus

__all__ = ["TERMINAL", "WriteAction", "WriteOutcome", "WriteStatus"]

# Once a row reaches one of these, the executor never touches it again (only an operator's
# manual retry can move failed/abandoned back to pending).
TERMINAL: frozenset[WriteStatus] = frozenset(
    {WriteStatus.SUCCEEDED, WriteStatus.VERIFIED, WriteStatus.FAILED, WriteStatus.ABANDONED}
)


@dataclass(frozen=True)
class WriteOutcome:
    write_id: uuid.UUID
    status: WriteStatus
    settled: bool  # True when status is terminal
    # True when the sync budget ran out before we could prove success OR failure. The M4B shell
    # then replies "we're confirming with the courier" and the retry job finishes the job.
    ambiguous_unresolved: bool
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in (WriteStatus.SUCCEEDED, WriteStatus.VERIFIED)
