"""TMS exception hierarchy.

TMSError
├─ TMSClientError            4xx: our request is wrong; retrying the same request can't help
│   ├─ TMSValidationError    400 / 422
│   ├─ TMSNotFound           404
│   ├─ TMSConflict           409 (probe: reattempt after opt-out → 409 OPTED_OUT)
│   │   └─ TMSIdempotencyConflict   same key, different payload (detected by US, see below)
│   └─ TMSAuthError          401 / 403
└─ TMSUnavailable            5xx / 429 / network, after retries or time budget ran out
"""

from __future__ import annotations


class TMSError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        method: str = "",
        path: str = "",
        body_excerpt: str = "",
        attempts: int = 0,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code  # TMS error code, e.g. BAD_DATE, NOT_SERVICEABLE, OPTED_OUT (probe)
        self.status = status
        self.method = method
        self.path = path
        self.body_excerpt = body_excerpt
        self.attempts = attempts

    def __str__(self) -> str:
        return (
            f"{self.args[0]} [{self.method} {self.path} status={self.status} code={self.code} attempts={self.attempts}]"
        )


class TMSClientError(TMSError):
    """4xx: never retried."""


class TMSValidationError(TMSClientError):
    """400/422: the TMS rejected the payload (bad date, slot, pincode…)."""


class TMSNotFound(TMSClientError):
    """404: unknown AWB / resource."""


class TMSConflict(TMSClientError):
    """409: the shipment's state forbids this write (e.g. after RTO or opt-out)."""


class TMSIdempotencyConflict(TMSConflict):
    """The Idempotency-Key was already used with a DIFFERENT payload.

    probe step_11b: the TMS does NOT reject this. It returns 200 with the ORIGINAL write's
    state, silently ignoring the new payload. So the client raises this itself when the
    returned state doesn't match what we asked for. It's a bug on our side (key derivation must
    include the payload), never a retry case.
    """


class TMSAuthError(TMSClientError):
    """401/403: bad or revoked API key."""


class TMSUnavailable(TMSError):
    """Retries or the time budget were exhausted on 5xx / 429 / network errors.

    `ambiguous` is the important part. It is True when at least one WRITE request actually
    left this process and we never learned its outcome (read timeout, connection dropped
    after sending, or a 5xx that the server may have produced after committing).
    A lost response does NOT mean a failed write: the TMS may have committed it. The caller
    (Module 5 outbox) must then verify via GET /v1/shipments/{awb} before deciding anything,
    and must NOT blindly re-send with a new key (that's how couriers get double-booked).
    For reads, and for writes that provably never left (connect errors), ambiguous is False.
    """

    def __init__(self, message: str, *, ambiguous: bool = False, budget_exhausted: bool = False, **kw) -> None:
        super().__init__(message, **kw)
        self.ambiguous = ambiguous
        self.budget_exhausted = budget_exhausted
