// Shapes returned by the backend console/chat/demo APIs (backend/app/api/*.py).

export type AttentionReason = "handed_to_ops" | "write_issue" | "guard_triggered" | "abuse" | "no_response";

export type ConversationRow = {
  id: string;
  awb: string;
  brand: string;
  reason_code: string;
  courier_remark: string | null;
  language: string | null;
  state: string;
  mode: "agent" | "human";
  outcome_type: string | null;
  needs_attention: boolean;
  attention_reasons: AttentionReason[];
  last_message_preview: { text: string; sender: string } | null;
  message_count: number;
  created_at: string;
  first_contact_at: string | null;
  updated_at: string;
  tenant_kind: string;
};

export type Facets = Record<"state" | "language" | "reason_code" | "brand" | "mode", Record<string, number>> & {
  needs_attention: { true: number };
};

export type ListResponse = {
  items: ConversationRow[];
  next_cursor: string | null;
  server_time: string;
  facets: Facets;
};

export type OpsMessage = {
  id: number;
  sender: "customer" | "agent" | "operator" | "system";
  author: string | null;
  text: string;
  template_id: string | null;
  lang: string | null;
  created_at: string;
};

export type WriteRow = {
  id: string;
  awb: string;
  action: string;
  status: string;
  payload: Record<string, unknown>;
  key_prefix: string;
  attempts: number;
  ambiguous: boolean;
  last_error: string | null;
  next_attempt_at: string | null;
  created_at: string;
  done_at: string | null;
  conversation_id: string | null;
};

export type TimelineEvent = {
  at: string;
  source: "local" | "tms";
  type: string;
  actor: string;
  data: Record<string, unknown>;
};

export type Detail = {
  conversation: {
    id: string;
    awb: string;
    brand: string;
    reason_code: string;
    state: string;
    mode: "agent" | "human";
    language: string | null;
    outcome_type: string | null;
    outcome_json: Record<string, unknown> | null;
    opted_out: boolean;
    abuse_flag: boolean;
    tms_calls: number;
    created_at: string;
    first_contact_at: string | null;
    resolved_at: string | null;
    closed_at: string | null;
    updated_at: string;
    tenant_kind: string;
  };
  ndr: {
    brand: string;
    reason_code: string;
    courier_remark: string | null;
    attempt_no: number | null;
    attempted_at: string | null;
    payment_mode: string | null;
    cod_amount: number | null;
    city: string | null;
    pincode: string | null;
    address_line1: string | null;
    customer_name: string | null;
    phone: string | null;
  };
  collected: {
    date: string | null;
    slot: string | null;
    line1: string | null;
    landmark: string | null;
    pincode: string | null;
    pending_action: string | null;
  };
  messages: OpsMessage[];
  writes: WriteRow[];
  timeline: TimelineEvent[];
  tms_timeline_available: boolean;
  chat_url: string;
  valid_reattempt_dates: { date: string; weekday: string }[];
  allowed_actions: string[];
};

export type WriteOutcome = {
  write_id: string;
  status: string;
  ok: boolean;
  settled: boolean;
  ambiguous_unresolved: boolean;
  error: string | null;
};

export type Breakdown = { key: string; contacted: number; rescued: number; rescued_pct: number | null };

export type Metrics = {
  range: { from: string; to: string };
  needs_attention_now: number;
  ndrs_ingested: number;
  contacted: number;
  responded: number;
  resolved: number;
  rescued: number;
  rescued_pct: number | null;
  rto_confirmed: number;
  opted_out: number;
  handed_to_ops: number;
  no_response: number;
  time_to_first_contact: { median_min: number | null; p90_min: number | null; pct_within_sla: number | null; sla_min: number };
  time_to_resolve: { median_min: number | null; p90_min: number | null; target_min: number };
  llm: {
    cost_inr: number;
    cost_per_rescue_inr: number | null;
    ceiling_per_rescue_inr: number;
    deferral_rate: number | null;
    calls: number;
  };
  tms: { writes_by_status: Record<string, number>; verified_share: number | null; avg_tms_calls: number | null };
  est_rto_cost_avoided_inr: { low: number; high: number; upper_bound: boolean };
  funnel: { step: string; count: number }[];
  by_language: Breakdown[];
  by_reason: Breakdown[];
  by_brand: Breakdown[];
  hourly: { hour_ist: string; contacted: number; resolved: number }[];
  definitions: Record<string, string>;
};

export type ChatMessage = { id: number; sender: string; text: string; created_at: string };

export type ChatInfo = {
  brand: string;
  awb_masked: string;
  language: string | null;
  state: string;
  with_team?: boolean;
  messages: ChatMessage[];
};
