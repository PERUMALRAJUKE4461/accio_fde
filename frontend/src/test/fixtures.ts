import type { ConversationRow, Detail, ListResponse, Metrics } from "../lib/types";

// Synthetic data only: no pilot-pack PII.
export function row(i: number, over: Partial<ConversationRow> = {}): ConversationRow {
  return {
    id: `00000000-0000-4000-8000-00000000000${i}`,
    awb: `TESTAWB00${i}`,
    brand: "TestBrand",
    reason_code: "CUSTOMER_NOT_REACHABLE",
    courier_remark: null,
    language: "en",
    state: "COLLECTING",
    mode: "agent",
    outcome_type: null,
    needs_attention: false,
    attention_reasons: [],
    last_message_preview: { text: `hello ${i}`, sender: "customer" },
    message_count: 3,
    created_at: "2026-12-23T05:00:00Z",
    first_contact_at: "2026-12-23T05:01:00Z",
    updated_at: `2026-12-23T05:0${i}:00Z`,
    tenant_kind: "real",
    ...over,
  };
}

export function listResponse(items: ConversationRow[]): ListResponse {
  return {
    items,
    next_cursor: null,
    server_time: "2026-12-23T06:00:00Z",
    facets: {
      state: { COLLECTING: items.length },
      language: { en: items.length },
      reason_code: { CUSTOMER_NOT_REACHABLE: items.length },
      brand: { TestBrand: items.length },
      mode: { agent: items.length },
      needs_attention: { true: items.filter((r) => r.needs_attention).length },
    },
  };
}

export function detail(over: Partial<Detail["conversation"]> = {}): Detail {
  return {
    conversation: {
      id: "00000000-0000-4000-8000-000000000001",
      awb: "TESTAWB001",
      brand: "TestBrand",
      reason_code: "CUSTOMER_NOT_REACHABLE",
      state: "HUMAN",
      mode: "human",
      language: "en",
      outcome_type: null,
      outcome_json: null,
      opted_out: false,
      abuse_flag: false,
      tms_calls: 2,
      created_at: "2026-12-25T05:00:00Z",
      first_contact_at: "2026-12-25T05:01:00Z",
      resolved_at: null,
      closed_at: null,
      updated_at: "2026-12-25T05:10:00Z",
      tenant_kind: "real",
      ...over,
    },
    ndr: {
      brand: "TestBrand",
      reason_code: "CUSTOMER_NOT_REACHABLE",
      courier_remark: "door locked",
      attempt_no: 1,
      attempted_at: "2026-12-25T04:00:00Z",
      payment_mode: "cod",
      cod_amount: 499,
      city: "Pune",
      pincode: "411001",
      address_line1: "[REDACTED]",
      customer_name: "T.",
      phone: "******0000",
    },
    collected: { date: null, slot: null, line1: null, landmark: null, pincode: null, pending_action: null },
    messages: [
      { id: 1, sender: "agent", author: null, text: "Hi, we missed you today.", template_id: "greet", lang: "en", created_at: "2026-12-25T05:01:00Z" },
      { id: 2, sender: "customer", author: null, text: "Deliver on Sunday", template_id: null, lang: "en", created_at: "2026-12-25T05:02:00Z" },
    ],
    writes: [],
    timeline: [],
    tms_timeline_available: true,
    chat_url: "/chat/tok",
    // Friday 25 Dec: Sunday is skipped, so Monday 28 is offered.
    valid_reattempt_dates: [
      { date: "2026-12-25", weekday: "Fri" },
      { date: "2026-12-26", weekday: "Sat" },
      { date: "2026-12-28", weekday: "Mon" },
    ],
    allowed_actions: ["reattempt", "address_update", "rto"],
  };
}

export function metrics(): Metrics {
  const b = (key: string) => ({ key, contacted: 4, rescued: 2, rescued_pct: 50 });
  return {
    range: { from: "2026-12-23", to: "2026-12-23" },
    needs_attention_now: 2,
    ndrs_ingested: 11,
    contacted: 10,
    responded: 8,
    resolved: 7,
    rescued: 5,
    rescued_pct: 50,
    rto_confirmed: 1,
    opted_out: 1,
    handed_to_ops: 1,
    no_response: 2,
    time_to_first_contact: { median_min: 30, p90_min: 51, pct_within_sla: 50, sla_min: 30 },
    time_to_resolve: { median_min: 60, p90_min: 92, target_min: 120 },
    llm: { cost_inr: 4, cost_per_rescue_inr: 0.8, ceiling_per_rescue_inr: 10, deferral_rate: 25, calls: 3 },
    tms: { writes_by_status: { succeeded: 7 }, verified_share: 12.5, avg_tms_calls: 3.2 },
    est_rto_cost_avoided_inr: { low: 750, high: 1000, upper_bound: true },
    funnel: [
      { step: "ingested", count: 11 },
      { step: "contacted", count: 10 },
      { step: "responded", count: 8 },
      { step: "resolved", count: 7 },
      { step: "rescued", count: 5 },
    ],
    by_language: [b("en"), b("hi")],
    by_reason: [b("CUSTOMER_NOT_REACHABLE")],
    by_brand: [b("TestBrand")],
    hourly: [{ hour_ist: "2026-12-23T10:00", contacted: 3, resolved: 1 }],
    definitions: {
      contacted: "NDRs where we sent at least one message.",
      responded: "Contacted NDRs where the customer replied.",
      resolved: "Conversations that reached an outcome.",
      rescued: "Resolved with a rescue action written to the TMS.",
      rescued_pct: "Rescued / contacted.",
      rto_confirmed: "RTO confirmed.",
      opted_out: "Opted out.",
      handed_to_ops: "Handed to ops.",
      no_response: "No reply.",
      est_rto_cost_avoided_inr: "UPPER-BOUND estimate. Rescued ≠ delivered.",
      funnel: "Funnel.",
      time_to_first_contact: "Minutes from NDR to first message.",
      time_to_resolve: "Minutes to resolve.",
      avg_tms_calls: "TMS calls.",
      verified_share: "Verified by read-back.",
      llm_cost_inr: "LLM spend.",
      cost_per_rescue_inr: "Cost per rescue.",
      llm_deferral_rate: "Deferral.",
    },
  };
}
