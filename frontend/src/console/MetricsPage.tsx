import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ErrorBanner, InfoTip, SkeletonRows } from "../components/Feedback";
import { api, qs } from "../lib/api";
import { inr, LANGUAGE_LABEL, minutes, REASON_LABEL } from "../lib/format";
import type { Breakdown, Metrics } from "../lib/types";

function istToday(): string {
  // en-CA formats as YYYY-MM-DD.
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
}

function daysAgo(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - n);
  return d.toISOString().slice(0, 10);
}

export default function MetricsPage() {
  const today = istToday();
  const [preset, setPreset] = useState<"today" | "7d" | "custom">("today");
  const [from, setFrom] = useState(today);
  const [to, setTo] = useState(today);
  const [brand, setBrand] = useState("");
  const [includeEval, setIncludeEval] = useState(false);

  const range = preset === "today" ? { from: today, to: today } : preset === "7d" ? { from: daysAgo(today, 6), to: today } : { from, to };
  const query = qs({ ...range, brand, include_eval: includeEval });
  const m = useQuery({ queryKey: ["metrics", query], queryFn: () => api<Metrics>(`/api/ops/metrics${query}`) });

  return (
    <div className="space-y-4">
      <div className="card flex flex-wrap items-end gap-3 p-3 text-sm">
        <div role="group" aria-label="Date range" className="flex gap-1">
          {(["today", "7d", "custom"] as const).map((p) => (
            <button key={p} type="button" aria-pressed={preset === p} onClick={() => setPreset(p)} className={`rounded-md px-3 py-1.5 ${preset === p ? "bg-slate-900 text-white" : "ring-1 ring-slate-200"}`}>
              {p === "today" ? "Today" : p === "7d" ? "7 days" : "Custom"}
            </button>
          ))}
        </div>
        {preset === "custom" && (
          <>
            <label>
              From <input type="date" className="input" value={from} onChange={(e) => setFrom(e.target.value)} />
            </label>
            <label>
              To <input type="date" className="input" value={to} onChange={(e) => setTo(e.target.value)} />
            </label>
          </>
        )}
        <label>
          Brand{" "}
          <select className="input" value={brand} onChange={(e) => setBrand(e.target.value)}>
            <option value="">All brands</option>
            {(m.data?.by_brand ?? []).map((b) => (
              <option key={b.key} value={b.key}>
                {b.key}
              </option>
            ))}
            {brand && !(m.data?.by_brand ?? []).some((b) => b.key === brand) && <option value={brand}>{brand}</option>}
          </select>
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={includeEval} onChange={(e) => setIncludeEval(e.target.checked)} />
          Include grader (eval) traffic
        </label>
      </div>
      {m.isLoading && <SkeletonRows />}
      {m.error && <ErrorBanner error={m.error} onRetry={() => m.refetch()} />}
      {m.data && <MetricsBody m={m.data} />}
    </div>
  );
}

export function MetricsBody({ m }: { m: Metrics }) {
  const d = m.definitions;
  const cards: [string, string, string][] = [
    ["Contacted", String(m.contacted), d.contacted],
    ["Responded", String(m.responded), d.responded],
    ["Resolved", String(m.resolved), d.resolved],
    ["Rescued", `${m.rescued}${m.rescued_pct !== null ? ` · ${m.rescued_pct}%` : ""}`, `${d.rescued} ${d.rescued_pct}`],
    ["RTO confirmed", String(m.rto_confirmed), d.rto_confirmed],
    ["Opted out", String(m.opted_out), d.opted_out],
    ["Handed to ops", String(m.handed_to_ops), d.handed_to_ops],
    ["No response", String(m.no_response), d.no_response],
    ["Est. RTO cost avoided", `${inr(m.est_rto_cost_avoided_inr.low)}–${inr(m.est_rto_cost_avoided_inr.high)}`, d.est_rto_cost_avoided_inr],
  ];
  const maxFunnel = Math.max(1, ...m.funnel.map((f) => f.count));
  return (
    <>
      <section aria-label="Headline metrics" className="grid grid-cols-3 gap-3 xl:grid-cols-9">
        {cards.map(([label, value, def]) => (
          <div key={label} className="card px-3 py-2">
            <div className="flex items-center text-xs text-slate-500">
              {label}
              <InfoTip text={def} label={`About ${label}`} />
            </div>
            <div className="mt-0.5 text-lg font-semibold tabular-nums">{value}</div>
          </div>
        ))}
      </section>

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="card p-4" aria-label="Funnel">
          <h2 className="mb-3 flex items-center text-sm font-semibold">
            Funnel <InfoTip text={d.funnel} />
          </h2>
          <ol className="space-y-2 text-sm">
            {m.funnel.map((f) => (
              <li key={f.step}>
                <div className="flex justify-between">
                  <span className="capitalize">{f.step}</span>
                  <span className="tabular-nums">{f.count}</span>
                </div>
                <div className="mt-0.5 h-2 rounded bg-slate-100">
                  <div className="h-2 rounded bg-slate-700" style={{ width: `${(f.count / maxFunnel) * 100}%` }} />
                </div>
              </li>
            ))}
          </ol>
        </section>

        <section className="card p-4 text-sm" aria-label="Service levels">
          <h2 className="mb-3 text-sm font-semibold">Service levels</h2>
          <dl className="space-y-1.5">
            <Row label="Contacted within 30 min" def={d.time_to_first_contact} value={m.time_to_first_contact.pct_within_sla === null ? "—" : `${m.time_to_first_contact.pct_within_sla}%`} />
            <Row label="First contact median / p90" value={`${minutes(m.time_to_first_contact.median_min)} / ${minutes(m.time_to_first_contact.p90_min)}`} />
            <Row label="Time to resolve median / p90" def={d.time_to_resolve} value={`${minutes(m.time_to_resolve.median_min)} / ${minutes(m.time_to_resolve.p90_min)}`} />
            <Row label="Target" value={`< ${minutes(m.time_to_resolve.target_min)}`} />
            <Row label="Avg TMS calls / conversation" def={d.avg_tms_calls} value={m.tms.avg_tms_calls ?? "—"} />
            <Row label="Writes verified by read-back" def={d.verified_share} value={m.tms.verified_share === null ? "—" : `${m.tms.verified_share}%`} />
          </dl>
        </section>

        <section className="card p-4 text-sm" aria-label="Cost">
          <h2 className="mb-3 text-sm font-semibold">LLM cost</h2>
          <dl className="space-y-1.5">
            <Row label="Total" def={d.llm_cost_inr} value={inr(m.llm.cost_inr)} />
            <Row label="Per rescued shipment" def={d.cost_per_rescue_inr} value={inr(m.llm.cost_per_rescue_inr)} />
            <Row label="LLM deferral rate" def={d.llm_deferral_rate} value={m.llm.deferral_rate === null ? "—" : `${m.llm.deferral_rate}%`} />
          </dl>
          <div className="mt-3 h-24" aria-hidden>
            <ResponsiveContainer>
              <BarChart data={[{ name: "₹/rescue", value: m.llm.cost_per_rescue_inr ?? 0 }]} layout="vertical">
                <XAxis type="number" domain={[0, Math.max(m.llm.ceiling_per_rescue_inr * 1.2, m.llm.cost_per_rescue_inr ?? 0)]} />
                <YAxis type="category" dataKey="name" width={70} />
                <Bar dataKey="value" fill="#334155" />
                <ReferenceLine x={m.llm.ceiling_per_rescue_inr} stroke="#e11d48" label={`₹${m.llm.ceiling_per_rescue_inr} ceiling`} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <BreakdownChart title="By language" rows={m.by_language} label={(k) => LANGUAGE_LABEL[k] ?? k} />
        <BreakdownChart title="By reason" rows={m.by_reason} label={(k) => REASON_LABEL[k] ?? k} />
        <BreakdownChart title="By brand" rows={m.by_brand} label={(k) => k} />
      </div>

      <section className="card p-4" aria-label="Hourly activity">
        <h2 className="mb-2 text-sm font-semibold">Contacted and resolved per hour (IST)</h2>
        <div className="h-56">
          <ResponsiveContainer>
            <LineChart data={fillHours(m.hourly)}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="hour" fontSize={11} />
              <YAxis allowDecimals={false} fontSize={11} />
              <Tooltip />
              <Legend />
              <Line type="linear" dataKey="contacted" stroke="#0f172a" dot={{ r: 2 }} />
              <Line type="linear" dataKey="resolved" stroke="#059669" dot={{ r: 2 }} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </section>
    </>
  );
}

type Hour = { hour_ist: string; contacted: number; resolved: number };

// The API only returns hours that had activity. Fill the gaps with zeros so the
// line drops to 0 in quiet hours instead of being drawn straight across them.
export function fillHours(rows: Hour[]): (Hour & { hour: string })[] {
  if (rows.length === 0) return [];
  const byHour = new Map(rows.map((r) => [r.hour_ist, r]));
  // hour_ist is "YYYY-MM-DDTHH:00" in IST; treat it as UTC only to step hour by hour.
  const toMs = (h: string) => Date.parse(`${h}:00Z`);
  const out: (Hour & { hour: string })[] = [];
  for (let t = toMs(rows[0].hour_ist); t <= toMs(rows[rows.length - 1].hour_ist); t += 3_600_000) {
    const key = new Date(t).toISOString().slice(0, 13) + ":00";
    const r = byHour.get(key) ?? { hour_ist: key, contacted: 0, resolved: 0 };
    out.push({ ...r, hour: key.slice(5).replace("T", " ") });
  }
  return out;
}

function Row({ label, value, def }: { label: string; value: React.ReactNode; def?: string }) {
  return (
    <div className="flex justify-between gap-2">
      <dt className="flex items-center text-slate-600">
        {label}
        {def && <InfoTip text={def} label={`About ${label}`} />}
      </dt>
      <dd className="tabular-nums">{value}</dd>
    </div>
  );
}

function BreakdownChart({ title, rows, label }: { title: string; rows: Breakdown[]; label: (k: string) => string }) {
  return (
    <section className="card p-4" aria-label={title}>
      <h2 className="mb-2 text-sm font-semibold">{title}</h2>
      <div className="h-48">
        <ResponsiveContainer>
          <BarChart data={rows.map((r) => ({ ...r, name: label(r.key) }))}>
            <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
            <XAxis dataKey="name" fontSize={11} />
            <YAxis allowDecimals={false} fontSize={11} />
            <Tooltip />
            <Legend />
            <Bar dataKey="contacted" fill="#94a3b8" />
            <Bar dataKey="rescued" fill="#0f172a" />
          </BarChart>
        </ResponsiveContainer>
      </div>
      {/* The numbers as text too: charts alone aren't accessible. */}
      <table className="mt-2 w-full text-xs text-slate-600">
        <tbody>
          {rows.map((r) => (
            <tr key={r.key}>
              <td>{label(r.key)}</td>
              <td className="text-right tabular-nums">
                {r.rescued}/{r.contacted} {r.rescued_pct !== null ? `(${r.rescued_pct}%)` : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
