import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ConfirmDialog, ErrorBanner, SkeletonRows } from "../components/Feedback";
import { LanguageBadge, ModeBadge, StateChip, WriteChip } from "../components/StatusChip";
import { api, ApiError } from "../lib/api";
import { formatIST, inr, REASON_LABEL, timeIST } from "../lib/format";
import type { Detail, OpsMessage, TimelineEvent, WriteOutcome, WriteRow } from "../lib/types";

const PILL_EVENTS: Record<string, string> = {
  human_takeover: "Taken over by",
  human_handback: "Handed back to the agent by",
  opted_out: "Customer opted out",
  handed_to_ops: "Agent handed to ops",
  closed: "Closed",
  guard_triggered: "Guard blocked a message",
};

export default function ConversationPage() {
  const { id = "" } = useParams();
  const detail = useQuery({
    queryKey: ["conversation", id],
    queryFn: () => api<Detail>(`/api/ops/conversations/${id}`),
    refetchInterval: 2000, // the transcript is live; TMS timeline is cached server-side (rate limit)
  });

  if (detail.isLoading) return <SkeletonRows rows={10} />;
  if (detail.error) return <ErrorBanner error={detail.error} onRetry={() => detail.refetch()} />;
  const d = detail.data!;
  return (
    <div className="space-y-3">
      <TakeoverBar d={d} />
      <div className="grid grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)] gap-4">
        <section aria-label="Transcript" className="card flex h-[calc(100vh-170px)] min-h-[480px] flex-col">
          <Transcript d={d} />
          <Composer d={d} />
        </section>
        <div className="space-y-4">
          {d.conversation.mode === "human" && !d.conversation.opted_out && <OperatorActions d={d} />}
          <CollectedCard d={d} />
          <WritesCard writes={d.writes} />
        </div>
        <div className="space-y-4">
          <ShipmentCard d={d} />
          <TimelineCard events={d.timeline} tmsAvailable={d.tms_timeline_available} />
        </div>
      </div>
    </div>
  );
}

function useRefresh(id: string) {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: ["conversation", id] });
}

// ------------------------------------------------------------------ takeover bar

function TakeoverBar({ d }: { d: Detail }) {
  const c = d.conversation;
  const refresh = useRefresh(c.id);
  const [confirm, setConfirm] = useState<"takeover" | "handback" | "close" | null>(null);
  const [closeReason, setCloseReason] = useState("");
  const action = useMutation({
    mutationFn: (kind: "takeover" | "handback" | "close") =>
      api(`/api/ops/conversations/${c.id}/${kind}`, { method: "POST", body: kind === "close" ? { reason: closeReason || "closed by ops" } : undefined }),
    onSuccess: () => {
      setConfirm(null);
      refresh();
    },
  });
  return (
    <div className="card flex flex-wrap items-center gap-3 px-4 py-2.5">
      <Link to="/console" className="text-sm text-slate-600 hover:underline">
        ← Inbox
      </Link>
      <h1 className="font-mono text-sm font-semibold">{c.awb}</h1>
      <span className="text-sm text-slate-600">{c.brand}</span>
      <StateChip state={c.state} />
      <ModeBadge mode={c.mode} />
      <LanguageBadge lang={c.language} />
      {c.tenant_kind === "eval" && <span className="rounded bg-violet-100 px-1.5 text-xs text-violet-700">eval</span>}
      <div className="ml-auto flex items-center gap-2">
        <a href={d.chat_url} target="_blank" rel="noreferrer" className="btn-secondary">
          Open customer view ↗
        </a>
        {c.mode === "agent" ? (
          <button type="button" className="btn-primary" onClick={() => setConfirm("takeover")} disabled={c.opted_out}>
            Take over
          </button>
        ) : (
          <button type="button" className="btn-secondary" onClick={() => setConfirm("handback")}>
            Hand back to agent
          </button>
        )}
        {!c.closed_at && (
          <button type="button" className="btn-secondary" onClick={() => setConfirm("close")}>
            Close
          </button>
        )}
      </div>
      {action.isError && <ErrorBanner error={action.error} />}
      {confirm && (
        <ConfirmDialog
          title={confirm === "takeover" ? "Take over this conversation?" : confirm === "handback" ? "Hand back to the agent?" : "Close this conversation?"}
          confirmLabel={confirm === "takeover" ? "Take over" : confirm === "handback" ? "Hand back" : "Close conversation"}
          danger={confirm === "close"}
          busy={action.isPending}
          onCancel={() => setConfirm(null)}
          onConfirm={() => action.mutate(confirm)}
        >
          {confirm === "takeover" && "The agent stops replying and the customer is told a teammate has joined. You reply and can write to the TMS."}
          {confirm === "handback" && "No message is sent now. The agent answers the customer's next message."}
          {confirm === "close" && (
            <label className="block">
              Reason
              <input className="input mt-1" value={closeReason} maxLength={200} onChange={(e) => setCloseReason(e.target.value)} placeholder="e.g. resolved on a phone call" />
            </label>
          )}
        </ConfirmDialog>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ transcript

type Item = { kind: "msg"; at: string; m: OpsMessage } | { kind: "pill"; at: string; text: string };

function Transcript({ d }: { d: Detail }) {
  const items = useMemo<Item[]>(() => {
    const msgs: Item[] = d.messages.map((m) => ({ kind: "msg", at: m.created_at, m }));
    const pills: Item[] = d.timeline
      .filter((e) => e.source === "local" && e.type in PILL_EVENTS)
      .map((e) => {
        const who = typeof e.data.operator === "string" ? ` ${e.data.operator}` : "";
        const reason = typeof e.data.reason === "string" && e.type === "handed_to_ops" ? ` (${e.data.reason})` : "";
        return { kind: "pill", at: e.at, text: `${PILL_EVENTS[e.type]}${who}${reason}` };
      });
    return [...msgs, ...pills].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  }, [d.messages, d.timeline]);

  const end = useRef<HTMLDivElement>(null);
  const count = d.messages.length;
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [count]);

  return (
    <div className="flex-1 space-y-2 overflow-y-auto bg-[#efeae2] p-4" aria-live="polite">
      {items.map((it, i) =>
        it.kind === "pill" ? (
          <div key={`p${i}`} className="flex justify-center">
            <span className="rounded-full bg-white/80 px-3 py-0.5 text-xs text-slate-600 shadow-sm">
              {it.text} · {timeIST(it.at)}
            </span>
          </div>
        ) : (
          <Bubble key={it.m.id} m={it.m} />
        ),
      )}
      <div ref={end} />
    </div>
  );
}

function Bubble({ m }: { m: OpsMessage }) {
  const customer = m.sender === "customer";
  const label = m.sender === "operator" ? `Ops: ${m.author ?? "ops"}` : m.sender === "agent" ? "Agent" : customer ? "Customer" : m.sender;
  return (
    <div className={`flex ${customer ? "justify-start" : "justify-end"}`}>
      <div className={`max-w-[80%] rounded-lg px-3 py-1.5 text-sm shadow-sm ${customer ? "bg-white" : m.sender === "operator" ? "bg-amber-100" : "bg-[#d9fdd3]"}`}>
        <div className="text-[11px] font-semibold text-slate-600">{label}</div>
        <p className="whitespace-pre-wrap break-words font-message">{m.text}</p>
        <div className="mt-0.5 flex justify-end gap-2 text-[10px] text-slate-600">
          {m.template_id && <span className="font-mono">{m.template_id}</span>}
          <span>{timeIST(m.created_at)}</span>
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ composer

function Composer({ d }: { d: Detail }) {
  const c = d.conversation;
  const refresh = useRefresh(c.id);
  const [text, setText] = useState("");
  const send = useMutation({
    mutationFn: () => api(`/api/ops/conversations/${c.id}/messages`, { method: "POST", body: { text } }),
    onSuccess: () => {
      setText(""); // only cleared on success: a blocked message keeps the draft for editing
      refresh();
    },
  });
  if (c.opted_out) {
    return (
      <div role="status" className="border-t border-slate-200 bg-zinc-100 px-4 py-3 text-sm text-zinc-700">
        The customer opted out. No messages can be sent.
      </div>
    );
  }
  const human = c.mode === "human";
  const blocked = send.error instanceof ApiError && send.error.status === 422 ? send.error : null;
  return (
    <form
      className="border-t border-slate-200 p-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (text.trim()) send.mutate();
      }}
    >
      {blocked && (
        <div role="alert" className="mb-2 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">
          <p className="font-medium">Not sent: {blocked.message}</p>
          <ul className="ml-4 list-disc">
            {blocked.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
      {send.error && !blocked && <ErrorBanner error={send.error} />}
      <div className="flex gap-2">
        <textarea
          aria-label="Message to customer"
          className="input min-h-[44px] flex-1 resize-none font-message"
          rows={2}
          maxLength={1000}
          disabled={!human}
          placeholder={human ? "Write to the customer…" : "Take over to reply"}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              if (text.trim()) send.mutate();
            }
          }}
        />
        <button type="submit" className="btn-primary" disabled={!human || !text.trim() || send.isPending}>
          Send
        </button>
      </div>
    </form>
  );
}

// ------------------------------------------------------------------ right-hand cards

function Card({ title, children, right }: { title: string; children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <section className="card p-4" aria-label={title}>
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-600">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-3 py-0.5 text-sm">
      <dt className="text-slate-600">{label}</dt>
      <dd className="text-right">{value ?? "—"}</dd>
    </div>
  );
}

function ShipmentCard({ d }: { d: Detail }) {
  const n = d.ndr;
  const [confirm, setConfirm] = useState(false);
  const reveal = useMutation({
    mutationFn: () => api<{ name: string | null; phone: string | null }>(`/api/ops/conversations/${d.conversation.id}/reveal-contact`, { method: "POST" }),
    onSuccess: () => setConfirm(false),
  });
  return (
    <Card title="Shipment">
      <dl>
        <Field label="AWB" value={<span className="font-mono">{d.conversation.awb}</span>} />
        <Field label="Brand" value={n.brand} />
        <Field label="Reason" value={REASON_LABEL[n.reason_code] ?? n.reason_code} />
        <Field label="Courier remark" value={n.courier_remark} />
        <Field label="Attempt" value={n.attempt_no ? `#${n.attempt_no}, ${formatIST(n.attempted_at)}` : null} />
        <Field label="Payment" value={n.payment_mode === "COD" && n.cod_amount !== null ? `COD ${inr(n.cod_amount)}` : n.payment_mode} />
        <Field label="City / pincode" value={[n.city, n.pincode].filter(Boolean).join(" · ")} />
        <Field label="Customer" value={reveal.data ? reveal.data.name : n.customer_name} />
        <Field label="Phone" value={reveal.data ? reveal.data.phone : n.phone} />
      </dl>
      {!reveal.data && (
        <button type="button" className="btn-secondary mt-2 w-full" onClick={() => setConfirm(true)}>
          Reveal contact
        </button>
      )}
      {reveal.isError && <ErrorBanner error={reveal.error} />}
      {confirm && (
        <ConfirmDialog title="Reveal customer contact?" confirmLabel="Reveal" busy={reveal.isPending} onCancel={() => setConfirm(false)} onConfirm={() => reveal.mutate()}>
          The full name and phone number will be shown. This is recorded on the timeline with your name.
        </ConfirmDialog>
      )}
    </Card>
  );
}

function CollectedCard({ d }: { d: Detail }) {
  const c = d.collected;
  const o = d.conversation;
  return (
    <Card title="Collected & outcome">
      <dl>
        <Field label="Date / slot" value={c.date ? `${c.date} · ${c.slot ?? "?"}` : null} />
        <Field label="Address" value={c.line1} />
        <Field label="Landmark" value={c.landmark} />
        <Field label="Pincode" value={c.pincode} />
        <Field label="Pending" value={c.pending_action} />
        <Field label="Outcome" value={o.outcome_type?.replace(/_/g, " ")} />
        <Field label="TMS calls" value={o.tms_calls} />
      </dl>
    </Card>
  );
}

function WritesCard({ writes }: { writes: WriteRow[] }) {
  const qc = useQueryClient();
  const retry = useMutation({
    mutationFn: (id: string) => api(`/api/ops/writes/${id}/retry`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["conversation"] }),
  });
  return (
    <Card title="TMS writes">
      {writes.length === 0 ? (
        <p className="text-sm text-slate-600">No writes yet.</p>
      ) : (
        <ul className="space-y-2">
          {writes.map((w) => (
            <li key={w.id} className="rounded border border-slate-100 p-2 text-sm">
              <div className="flex items-center gap-2">
                <span className="font-medium">{w.action.replace(/_/g, " ")}</span>
                <WriteChip status={w.status} />
                {w.ambiguous && <span className="text-xs text-amber-700">ambiguous (verified by read-back)</span>}
                <span className="ml-auto text-xs text-slate-600">{w.attempts} attempt(s)</span>
              </div>
              <code className="mt-1 block truncate text-xs text-slate-600">
                {JSON.stringify(w.payload)} · key {w.key_prefix}…
              </code>
              {w.last_error && <p className="mt-1 text-xs text-rose-700">{w.last_error}</p>}
              {(w.status === "failed" || w.status === "abandoned") && (
                <button type="button" className="btn-secondary mt-1" onClick={() => retry.mutate(w.id)} disabled={retry.isPending}>
                  Retry
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {retry.isError && <ErrorBanner error={retry.error} />}
    </Card>
  );
}

const ACTOR_ICON: Record<string, string> = { agent: "🤖", operator: "👤", customer: "💬", system: "⚙️", tms: "🚚" };

function TimelineCard({ events, tmsAvailable }: { events: TimelineEvent[]; tmsAvailable: boolean }) {
  return (
    <Card title="Timeline">
      {!tmsAvailable && (
        <p role="status" className="mb-2 rounded bg-amber-50 px-2 py-1 text-xs text-amber-800">
          TMS timeline unavailable right now; showing our own events.
        </p>
      )}
      {/* tabIndex: a scrollable region must be reachable by keyboard (WCAG 2.1.1). */}
      <ol tabIndex={0} aria-label="Timeline events" className="relative max-h-[420px] space-y-2 overflow-y-auto border-l border-slate-200 pl-4">
        {events.map((e, i) => (
          <li key={i} className="text-sm">
            <span aria-hidden className="absolute -left-2 text-xs">
              {ACTOR_ICON[e.actor] ?? "•"}
            </span>
            <div className="flex justify-between gap-2">
              <span className={e.source === "tms" ? "text-indigo-700" : ""}>
                {e.type.replace(/_/g, " ")} <span className="text-xs text-slate-600">({e.source === "tms" ? "TMS" : e.actor})</span>
              </span>
              <time className="shrink-0 text-xs text-slate-600">{formatIST(e.at)}</time>
            </div>
            {Object.keys(e.data ?? {}).length > 0 && (
              <code className="block truncate text-xs text-slate-600">{JSON.stringify(e.data)}</code>
            )}
          </li>
        ))}
      </ol>
    </Card>
  );
}

// ------------------------------------------------------------------ operator actions

type ActionKind = "reattempt" | "address_update" | "prepaid" | "rto";

const ENDPOINT: Record<ActionKind, string> = {
  reattempt: "reattempt",
  address_update: "address",
  prepaid: "payment-mode",
  rto: "rto",
};

export function OperatorActions({ d }: { d: Detail }) {
  const c = d.conversation;
  const refresh = useRefresh(c.id);
  const allowed = d.allowed_actions.filter((a): a is ActionKind => a in ENDPOINT);
  const [kind, setKind] = useState<ActionKind | "">(allowed[0] ?? "");
  const [date, setDate] = useState(d.valid_reattempt_dates[0]?.date ?? "");
  const [slot, setSlot] = useState("morning");
  const [line1, setLine1] = useState("");
  const [landmark, setLandmark] = useState("");
  const [pincode, setPincode] = useState("");
  const [rtoReason, setRtoReason] = useState("");
  const [confirming, setConfirming] = useState(false);

  const payload: Record<string, unknown> =
    kind === "reattempt"
      ? { date, slot }
      : kind === "address_update"
        ? { line1, landmark: landmark || null, pincode, city: d.ndr.city }
        : kind === "rto"
          ? { reason: rtoReason || "Confirmed by ops" }
          : kind === "prepaid"
            ? { mode: "prepaid" }
            : {};
  const pinOk = /^[1-9]\d{5}$/.test(pincode);
  const valid = kind === "reattempt" ? !!date && !!slot : kind === "address_update" ? pinOk && line1.trim().length > 0 : kind !== "";

  const run = useMutation({
    mutationFn: () =>
      api<WriteOutcome>(`/api/ops/conversations/${c.id}/actions`, {
        method: "POST",
        body: { action: kind, payload: kind === "prepaid" ? {} : payload },
      }),
    onSuccess: () => {
      setConfirming(false);
      refresh();
    },
    onError: () => setConfirming(false),
  });

  if (allowed.length === 0) return null;
  return (
    <Card title="Operator actions">
      <form
        className="space-y-3 text-sm"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) setConfirming(true);
        }}
      >
        <label className="block">
          Action
          <select className="input mt-1" value={kind} onChange={(e) => setKind(e.target.value as ActionKind)} aria-label="Action">
            {allowed.map((a) => (
              <option key={a} value={a}>
                {{ reattempt: "Schedule re-attempt", address_update: "Update address", prepaid: "Switch to prepaid", rto: "Confirm RTO" }[a]}
              </option>
            ))}
          </select>
        </label>

        {kind === "reattempt" && (
          <>
            <label className="block">
              Date
              <select className="input mt-1" aria-label="Re-attempt date" value={date} onChange={(e) => setDate(e.target.value)}>
                {d.valid_reattempt_dates.map((v) => (
                  <option key={v.date} value={v.date}>
                    {v.weekday}, {v.date}
                  </option>
                ))}
              </select>
            </label>
            <fieldset>
              <legend>Slot</legend>
              <div className="mt-1 flex gap-3">
                {["morning", "afternoon", "evening"].map((s) => (
                  <label key={s} className="flex items-center gap-1">
                    <input type="radio" name="slot" value={s} checked={slot === s} onChange={() => setSlot(s)} />
                    {s}
                  </label>
                ))}
              </div>
            </fieldset>
          </>
        )}

        {kind === "address_update" && (
          <>
            <label className="block">
              Address line
              <input className="input mt-1" value={line1} onChange={(e) => setLine1(e.target.value)} />
            </label>
            <label className="block">
              Landmark
              <input className="input mt-1" value={landmark} onChange={(e) => setLandmark(e.target.value)} />
            </label>
            <label className="block">
              Pincode
              <input
                className="input mt-1"
                inputMode="numeric"
                maxLength={6}
                value={pincode}
                aria-invalid={pincode.length > 0 && !pinOk}
                onChange={(e) => setPincode(e.target.value.replace(/\D/g, ""))}
              />
            </label>
            {pincode.length > 0 && !pinOk && <p className="text-xs text-rose-700">6 digits, not starting with 0.</p>}
            <p className="text-xs text-slate-600">The server checks serviceability before writing.</p>
          </>
        )}

        {kind === "rto" && (
          <label className="block">
            Reason
            <input className="input mt-1" value={rtoReason} onChange={(e) => setRtoReason(e.target.value)} placeholder="e.g. customer refused on call" />
          </label>
        )}

        <button type="submit" className="btn-primary w-full" disabled={!valid}>
          Review & write to TMS
        </button>
      </form>

      {run.isError && <ErrorBanner error={run.error} />}
      {run.data && <OutcomeNote o={run.data} />}

      {confirming && kind && (
        <ConfirmDialog title="Write this to the TMS?" confirmLabel="Write" busy={run.isPending} onCancel={() => setConfirming(false)} onConfirm={() => run.mutate()}>
          <p>Exactly this will be sent:</p>
          <pre data-testid="action-payload" className="mt-2 overflow-x-auto rounded bg-slate-900 p-2 text-xs text-slate-100">
            {`POST /v1/shipments/${c.awb}/${ENDPOINT[kind]}\n${JSON.stringify(payload, null, 2)}`}
          </pre>
        </ConfirmDialog>
      )}
    </Card>
  );
}

function OutcomeNote({ o }: { o: WriteOutcome }) {
  const text = o.ok
    ? `Done: the TMS ${o.status === "verified" ? "confirmed it on read-back" : "accepted it"}.`
    : o.ambiguous_unresolved || !o.settled
      ? "Still confirming with the TMS; the retry job will finish it."
      : `Failed: ${o.error ?? o.status}`;
  return (
    <p role="status" className={`mt-2 rounded px-2 py-1 text-sm ${o.ok ? "bg-emerald-50 text-emerald-800" : "bg-amber-50 text-amber-800"}`}>
      <WriteChip status={o.status} /> {text}
    </p>
  );
}
