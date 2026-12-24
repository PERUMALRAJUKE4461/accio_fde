"""Ops metrics, computed in SQL. One function per metric family; DEFINITIONS (returned with every
response) is what the console shows on hover, so the numbers and their meaning travel together.

Scope of every metric: conversations created in [start, end) (IST days chosen by the caller),
excluding grader eval tenants unless include_eval, optionally one brand, and excluding
conversations superseded by a re-test of the same AWB (they would double count).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

RESCUE_ACTIONS = ("reattempt", "address_update", "prepaid")
RTO_COST_LOW_INR = 150
RTO_COST_HIGH_INR = 200
COST_CEILING_PER_RESCUE_INR = 10.0  # Ritu's ceiling from the brief: reference line on the chart
SLA_FIRST_CONTACT_MIN = 30
TARGET_RESOLVE_MIN = 120

DEFINITIONS: dict[str, str] = {
    "ndrs_ingested": "NDR events received (webhook, poller, demo or eval) in the period.",
    "contacted": "Conversations where we sent the customer at least one message.",
    "responded": "Contacted conversations with at least one customer message.",
    "resolved": "Conversations that ended with a recorded outcome (a TMS write, opt-out, or closed by ops).",
    "rescued": "Conversations whose LAST successful TMS write is a re-attempt, address update or prepaid switch "
    "(succeeded or verified). A later RTO un-rescues it.",
    "rescued_pct": "rescued / contacted × 100.",
    "rto_confirmed": "Conversations whose last successful TMS write is an RTO.",
    "opted_out": "Conversations where the customer said STOP (or an equivalent).",
    "handed_to_ops": "Conversations the agent handed to the human desk at least once.",
    "no_response": "Customer never replied after the opening and one reminder.",
    "time_to_first_contact": "Minutes from the failed delivery attempt (NDR attempted_at) to our first message. "
    f"SLA: within {SLA_FIRST_CONTACT_MIN} min.",
    "time_to_resolve": f"Minutes from first contact to resolution (target < {TARGET_RESOLVE_MIN} min).",
    "llm_cost_inr": "Total LLM spend (₹) on these conversations. The LLM is only called when the rules are unsure.",
    "cost_per_rescue_inr": f"LLM ₹ / rescued shipments. Reference ceiling ₹{COST_CEILING_PER_RESCUE_INR:.0f}.",
    "llm_deferral_rate": "LLM calls / customer messages: how often the rules deferred to the LLM.",
    "writes_by_status": "Outbox rows (TMS writes) per status.",
    "verified_share": "Successful writes confirmed only by reading the shipment back (the TMS lost the response).",
    "avg_tms_calls": "Average TMS API calls per finished conversation (each key allows 30/min).",
    "est_rto_cost_avoided_inr": f"UPPER-BOUND estimate: rescued × ₹{RTO_COST_LOW_INR}–₹{RTO_COST_HIGH_INR} "
    "(typical forward+reverse RTO cost). Rescued ≠ delivered: whether the re-attempt actually "
    "delivers comes from courier data we don't have yet.",
    "funnel": "ingested → contacted → responded → resolved → rescued.",
}


@dataclass(frozen=True)
class Scope:
    start: datetime
    end: datetime
    include_eval: bool
    brand: str | None

    def params(self) -> dict[str, Any]:
        return {"start": self.start, "end": self.end, "include_eval": self.include_eval, "brand": self.brand}


# One row per conversation in scope, with what every metric needs. A CTE (not a view) keeps the
# whole definition readable in one place.
SCOPE_CTE = """
WITH scope AS (
  SELECT c.id, c.language, c.reason_code, c.brand, c.state, c.tms_calls,
         c.first_contact_at, c.resolved_at, c.closed_at, c.outcome_type, n.attempted_at,
         (SELECT w.action FROM tms_writes w
           WHERE w.conversation_id = c.id AND w.status IN ('succeeded', 'verified')
           ORDER BY w.seq DESC LIMIT 1) AS last_ok_action,
         EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.direction = 'in') AS responded,
         EXISTS (SELECT 1 FROM shipment_events e
                  WHERE e.conversation_id = c.id AND e.type = 'handed_to_ops') AS handed
  FROM conversations c
  JOIN tenants t ON t.id = c.tenant_id
  JOIN ndr_events n ON n.id = c.ndr_event_id
  WHERE c.created_at >= :start AND c.created_at < :end
    AND (:include_eval OR t.kind <> 'eval')
    AND (CAST(:brand AS text) IS NULL OR c.brand = CAST(:brand AS text))
    AND c.outcome_type IS DISTINCT FROM 'superseded'
)
"""
_RESCUED = "last_ok_action IN ('reattempt', 'address_update', 'prepaid')"
_RESOLVED = "(outcome_type IS NOT NULL OR resolved_at IS NOT NULL)"


async def ndrs_ingested(s: AsyncSession, sc: Scope) -> int:
    sql = """
      SELECT count(*) FROM ndr_events n JOIN tenants t ON t.id = n.tenant_id
      WHERE n.first_seen_at >= :start AND n.first_seen_at < :end
        AND (:include_eval OR t.kind <> 'eval')
        AND (CAST(:brand AS text) IS NULL OR n.brand = CAST(:brand AS text))
    """
    return (await s.execute(text(sql), sc.params())).scalar_one()


async def outcome_counts(s: AsyncSession, sc: Scope) -> dict[str, int]:
    sql = (
        SCOPE_CTE
        + f"""
      SELECT count(*) FILTER (WHERE first_contact_at IS NOT NULL) AS contacted,
             count(*) FILTER (WHERE first_contact_at IS NOT NULL AND responded) AS responded,
             count(*) FILTER (WHERE {_RESOLVED}) AS resolved,
             count(*) FILTER (WHERE {_RESCUED}) AS rescued,
             count(*) FILTER (WHERE last_ok_action = 'rto') AS rto_confirmed,
             count(*) FILTER (WHERE state = 'OPTED_OUT') AS opted_out,
             count(*) FILTER (WHERE handed) AS handed_to_ops,
             count(*) FILTER (WHERE state = 'NO_RESPONSE') AS no_response
      FROM scope
    """
    )
    return dict((await s.execute(text(sql), sc.params())).mappings().one())


async def timings(s: AsyncSession, sc: Scope) -> dict[str, Any]:
    """Percentiles in minutes. percentile_cont interpolates (the median of 10 and 20 is 15)."""
    sql = (
        SCOPE_CTE
        + f"""
      SELECT
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM first_contact_at - attempted_at) / 60)
          FILTER (WHERE first_contact_at IS NOT NULL AND attempted_at IS NOT NULL) AS ftc_median,
        percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM first_contact_at - attempted_at) / 60)
          FILTER (WHERE first_contact_at IS NOT NULL AND attempted_at IS NOT NULL) AS ftc_p90,
        avg(CASE WHEN first_contact_at - attempted_at <= interval '{SLA_FIRST_CONTACT_MIN} minutes'
                 THEN 1.0 ELSE 0.0 END)
          FILTER (WHERE first_contact_at IS NOT NULL AND attempted_at IS NOT NULL) AS ftc_within_sla,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - first_contact_at) / 60)
          FILTER (WHERE resolved_at IS NOT NULL AND first_contact_at IS NOT NULL) AS ttr_median,
        percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at - first_contact_at) / 60)
          FILTER (WHERE resolved_at IS NOT NULL AND first_contact_at IS NOT NULL) AS ttr_p90
      FROM scope
    """
    )
    r = (await s.execute(text(sql), sc.params())).mappings().one()
    f = _round
    return {
        "time_to_first_contact": {
            "median_min": f(r["ftc_median"]),
            "p90_min": f(r["ftc_p90"]),
            "pct_within_sla": f(r["ftc_within_sla"] * 100 if r["ftc_within_sla"] is not None else None),
            "sla_min": SLA_FIRST_CONTACT_MIN,
        },
        "time_to_resolve": {
            "median_min": f(r["ttr_median"]),
            "p90_min": f(r["ttr_p90"]),
            "target_min": TARGET_RESOLVE_MIN,
        },
    }


async def llm_costs(s: AsyncSession, sc: Scope) -> dict[str, Any]:
    sql = (
        SCOPE_CTE
        + """
      SELECT coalesce(sum(m.llm_cost_inr), 0) AS cost,
             coalesce(sum(m.llm_calls), 0) AS calls,
             count(*) FILTER (WHERE m.direction = 'in') AS inbound
      FROM messages m JOIN scope ON scope.id = m.conversation_id
    """
    )
    r = (await s.execute(text(sql), sc.params())).mappings().one()
    return {"cost_inr": float(r["cost"]), "calls": int(r["calls"]), "inbound_messages": int(r["inbound"])}


async def tms_stats(s: AsyncSession, sc: Scope) -> dict[str, Any]:
    by_status_sql = (
        SCOPE_CTE
        + """
      SELECT w.status, count(*) FROM tms_writes w JOIN scope ON scope.id = w.conversation_id GROUP BY w.status
    """
    )
    by_status = {k: v for k, v in (await s.execute(text(by_status_sql), sc.params())).all()}
    calls_sql = (
        SCOPE_CTE
        + """
      SELECT avg(tms_calls) FROM scope WHERE resolved_at IS NOT NULL OR closed_at IS NOT NULL
    """
    )
    avg_calls = (await s.execute(text(calls_sql), sc.params())).scalar()
    ok = by_status.get("succeeded", 0) + by_status.get("verified", 0)
    return {
        "writes_by_status": by_status,
        "verified_share": _round(by_status.get("verified", 0) / ok * 100) if ok else None,
        "avg_tms_calls": _round(avg_calls),
    }


async def breakdown(s: AsyncSession, sc: Scope, column: str) -> list[dict[str, Any]]:
    if column not in ("language", "reason_code", "brand"):  # never interpolate caller input
        raise ValueError(column)
    sql = (
        SCOPE_CTE
        + f"""
      SELECT coalesce({column}, 'unknown') AS key,
             count(*) FILTER (WHERE first_contact_at IS NOT NULL) AS contacted,
             count(*) FILTER (WHERE {_RESCUED}) AS rescued
      FROM scope GROUP BY 1 ORDER BY 2 DESC, 1
    """
    )
    rows = (await s.execute(text(sql), sc.params())).mappings().all()
    return [{**r, "rescued_pct": _pct(r["rescued"], r["contacted"])} for r in rows]


async def hourly(s: AsyncSession, sc: Scope) -> list[dict[str, Any]]:
    """Contacted / resolved per IST hour bucket (by when it happened, not when it was created)."""
    sql = (
        SCOPE_CTE
        + """
      SELECT bucket, sum(contacted) AS contacted, sum(resolved) AS resolved FROM (
        SELECT date_trunc('hour', first_contact_at AT TIME ZONE 'Asia/Kolkata') AS bucket, 1 AS contacted, 0 AS resolved
          FROM scope WHERE first_contact_at IS NOT NULL
        UNION ALL
        SELECT date_trunc('hour', coalesce(resolved_at, closed_at) AT TIME ZONE 'Asia/Kolkata'), 0, 1
          FROM scope WHERE (outcome_type IS NOT NULL OR resolved_at IS NOT NULL)
                       AND coalesce(resolved_at, closed_at) IS NOT NULL
      ) x GROUP BY bucket ORDER BY bucket
    """
    )
    rows = (await s.execute(text(sql), sc.params())).all()
    return [{"hour_ist": b.strftime("%Y-%m-%dT%H:00"), "contacted": int(c), "resolved": int(r)} for b, c, r in rows]


async def compute(s: AsyncSession, sc: Scope) -> dict[str, Any]:
    counts = await outcome_counts(s, sc)
    ingested = await ndrs_ingested(s, sc)
    llm = await llm_costs(s, sc)
    rescued = counts["rescued"]
    return {
        "ndrs_ingested": ingested,
        **counts,
        "rescued_pct": _pct(rescued, counts["contacted"]),
        **await timings(s, sc),
        "llm": {
            "cost_inr": round(llm["cost_inr"], 2),
            "cost_per_rescue_inr": round(llm["cost_inr"] / rescued, 2) if rescued else None,
            "ceiling_per_rescue_inr": COST_CEILING_PER_RESCUE_INR,
            "deferral_rate": _round(llm["calls"] / llm["inbound_messages"] * 100) if llm["inbound_messages"] else None,
            "calls": llm["calls"],
        },
        "tms": await tms_stats(s, sc),
        "est_rto_cost_avoided_inr": {
            "low": rescued * RTO_COST_LOW_INR,
            "high": rescued * RTO_COST_HIGH_INR,
            "upper_bound": True,
        },
        "funnel": [
            {"step": "ingested", "count": ingested},
            {"step": "contacted", "count": counts["contacted"]},
            {"step": "responded", "count": counts["responded"]},
            {"step": "resolved", "count": counts["resolved"]},
            {"step": "rescued", "count": rescued},
        ],
        "by_language": await breakdown(s, sc, "language"),
        "by_reason": await breakdown(s, sc, "reason_code"),
        "by_brand": await breakdown(s, sc, "brand"),
        "hourly": await hourly(s, sc),
        "definitions": DEFINITIONS,
    }


def _pct(n: int, d: int) -> float | None:
    return round(n / d * 100, 1) if d else None


def _round(x: Any) -> float | None:
    return round(float(x), 1) if x is not None else None
