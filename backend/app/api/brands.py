"""Brand settings in the ops console (G2): list + edit tone, allowed actions, languages, reminder
minutes and the ops contact. Changes apply from the customer's NEXT turn: the orchestrator reads
brand_configs on every turn (orchestrator._load), nothing is cached. Every edit is audited in
brand_config_changes (operator + {field: [before, after]}).
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import operator_name, require_ops
from app.db import get_session_factory
from app.models import ALL_ACTIONS, ALL_LANGUAGES, BrandConfig, BrandConfigChange
from app.safety.guard import check_outbound
from app.safety.pii import _PHONE

router = APIRouter(prefix="/api/ops", tags=["brands"], dependencies=[Depends(require_ops)])

EDITABLE = ("tone", "allowed_actions", "languages", "reminder_minutes", "ops_contact")


def _out(b: BrandConfig) -> dict[str, Any]:
    return {
        "brand": b.brand,
        "tone": b.tone,
        "allowed_actions": list(b.allowed_actions),
        "languages": list(b.languages),
        "reminder_minutes": b.reminder_minutes,
        "ops_contact": b.ops_contact,
        "in_pilot": b.in_pilot,
    }


class BrandUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tone: Literal["friendly", "formal"]
    allowed_actions: list[str] = Field(min_length=1)
    languages: list[str] = Field(min_length=1)
    reminder_minutes: int = Field(ge=5, le=1440)
    ops_contact: str = Field(min_length=1, max_length=120)

    @field_validator("allowed_actions")
    @classmethod
    def _actions(cls, v: list[str]) -> list[str]:
        if bad := sorted(set(v) - set(ALL_ACTIONS)):
            raise ValueError(f"unknown actions: {bad}")
        if "opt_out" not in v:
            raise ValueError("opt_out can't be disabled: a customer's STOP must always be honoured")
        return sorted(set(v))

    @field_validator("languages")
    @classmethod
    def _languages(cls, v: list[str]) -> list[str]:
        if bad := sorted(set(v) - set(ALL_LANGUAGES)):
            raise ValueError(f"unknown languages: {bad}")
        return list(dict.fromkeys(v))  # dedupe, keep order: the first one is the fallback language

    @field_validator("ops_contact")
    @classmethod
    def _contact(cls, v: str) -> str:
        """It is pasted into customer replies (abuse_close, handoffs), so it must pass the same
        outbound guard: no URL, no amount, no promise word; digits only as a valid Indian phone."""
        v = " ".join(v.split())
        digits_left = _PHONE.sub("", v)
        if any(ch.isdigit() for ch in digits_left):
            raise ValueError("ops_contact: numbers must be a valid 10-digit Indian phone number")
        phones = [m.group(0) for m in _PHONE.finditer(v)]
        verdict = check_outbound(v, allowed_numbers=phones)
        if not verdict.ok:
            raise ValueError(f"ops_contact rejected by the outbound guard: {verdict.reasons}")
        return v


@router.get("/brands")
async def list_brands(sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory)) -> dict:
    async with sf() as s:
        rows = (await s.execute(select(BrandConfig).order_by(BrandConfig.brand))).scalars().all()
    return {"brands": [_out(b) for b in rows], "all_actions": ALL_ACTIONS, "all_languages": ALL_LANGUAGES}


@router.put("/brands/{brand}")
async def update_brand(
    brand: str,
    body: BrandUpdate,
    operator: str = Depends(operator_name),
    sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    async with sf() as s, s.begin():
        row = (await s.execute(select(BrandConfig).where(BrandConfig.brand == brand).with_for_update())).scalar()
        if row is None:
            raise HTTPException(404, "brand not found")
        new = body.model_dump()
        changes = {f: [getattr(row, f), new[f]] for f in EDITABLE if getattr(row, f) != new[f]}
        for f in changes:
            setattr(row, f, new[f])
        if changes:
            s.add(BrandConfigChange(brand=brand, operator=operator, changes=changes))
        out = _out(row)
    return {"brand": out, "changed": sorted(changes)}


@router.get("/brands/{brand}/changes")
async def brand_changes(brand: str, sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory)) -> dict:
    async with sf() as s:
        rows = (
            await s.execute(
                select(BrandConfigChange)
                .where(BrandConfigChange.brand == brand)
                .order_by(BrandConfigChange.created_at.desc())
                .limit(50)
            )
        ).scalars()
        return {
            "changes": [{"operator": c.operator, "changes": c.changes, "at": c.created_at.isoformat()} for c in rows]
        }
