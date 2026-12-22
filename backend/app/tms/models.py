"""Pydantic models for TMS payloads.

extra="allow" everywhere: the sandbox docs list endpoints but not response shapes, so an
unexpected new field must never break parsing. Shapes marked "probe" were confirmed by
scripts/probe_tms.py (docs/tms-observations.md, run 2026-12-22).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


class Customer(_Model):
    name: str
    phone: str
    preferred_language: str | None = None


class Address(_Model):
    line1: str
    city: str
    pincode: str
    landmark: str | None = None


class Item(_Model):
    sku: str
    name: str
    qty: int


class NDREvent(_Model):
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str
    attempt_no: int
    attempted_at: datetime
    payment_mode: str
    cod_amount: float
    customer: Customer
    address: Address
    items: list[Item] = Field(default_factory=list)
    status: str | None = None


class NDRPage(_Model):
    items: list[NDREvent]
    page: int | None = None
    next_page: int | None = None


# probe step_02: real page = {"data": [...], "page", "per_page", "total", "next_page"}; next_page is the
# next page number, null on the last page. Other wrapper keys are fallbacks in case it changes.
NDR_PAGE_KEYS = ("data", "items", "results", "ndrs")


def parse_ndr_page(body: Any) -> NDRPage:
    """Accept {"data": [...], "page", "next_page"} (or another known wrapper key), or a bare list."""
    if isinstance(body, list):
        return NDRPage(items=body)
    if not isinstance(body, dict):
        raise ValueError(f"unexpected NDR page body type: {type(body).__name__}")
    for key in NDR_PAGE_KEYS:
        if isinstance(body.get(key), list):
            return NDRPage(items=body[key], page=body.get("page"), next_page=body.get("next_page"))
    raise ValueError(f"no NDR list in page body (keys: {sorted(body)})")


class Shipment(_Model):
    """probe steps 11/12: top-level object, no wrapper.

    timeline entries look like {"at": iso, "event": "DELIVERY_FAILED" | "REATTEMPT_SCHEDULED" |
    "ADDRESS_UPDATED" | …, "detail": str}.
    """

    awb: str
    status: str | None = None  # NDR | REATTEMPT_SCHEDULED | RTO_CONFIRMED (observed)
    next_attempt: dict[str, Any] | None = None  # {"date", "slot"} once scheduled
    opted_out: bool = False
    timeline: list[dict[str, Any]] = Field(default_factory=list)

    def events(self, name: str) -> list[dict[str, Any]]:
        """Timeline entries with this event name (used for read-after-write verification in M5)."""
        return [e for e in self.timeline if e.get("event") == name]


def parse_shipment(body: Any) -> Shipment:
    return Shipment.model_validate(body)


class PincodeResult(_Model):
    """probe step_08: {"pincode", "valid", "serviceable"}; a 5-digit pincode is 200 valid=false."""

    pincode: str
    serviceable: bool
    valid: bool | None = None


def parse_pincode(pincode: str, body: Any) -> PincodeResult:
    data = body if isinstance(body, dict) else {}
    return PincodeResult.model_validate(
        {**data, "pincode": str(data.get("pincode", pincode)), "serviceable": bool(data.get("serviceable", False))}
    )


class WriteResult(_Model):
    """The shipment state the TMS returns after a write: {"awb", "status", "next_attempt",
    "address", "payment_mode", "payment_link", "opted_out"} (probe steps 10-15).

    `replayed` stays for forward compatibility, but probe step_11a found NO replay signal: a
    replayed key returns a byte-identical 200 and no header. So against the real sandbox it is
    always False, and code must not rely on it.
    """

    raw: dict[str, Any] = Field(default_factory=dict)
    replayed: bool = False


def parse_write(body: Any, headers: dict[str, str]) -> WriteResult:
    raw = body if isinstance(body, dict) else {"body": body}
    lowered = {k.lower(): v for k, v in headers.items()}
    replayed = lowered.get("idempotent-replayed", "").lower() == "true" or raw.get("replayed") is True
    return WriteResult(raw=raw, replayed=replayed)
