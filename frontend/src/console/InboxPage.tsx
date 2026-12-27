import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { EmptyState, ErrorBanner, InfoTip, SkeletonRows } from "../components/Feedback";
import { LanguageBadge, ModeBadge, StateChip, stateLabel } from "../components/StatusChip";
import { api, qs } from "../lib/api";
import { daysAgo, inr, istToday, LANGUAGE_LABEL, minutes, REASON_LABEL, relative } from "../lib/format";
import { mergeRows, sinceWithOverlap } from "../lib/rows";
import type { ConversationRow, Facets, ListResponse, Metrics } from "../lib/types";

const MULTI = ["state", "language", "reason_code", "brand"] as const;
const POLL_MS = 3000;

function useFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(
    () => ({
      state: params.getAll("state"),
      language: params.getAll("language"),
      reason_code: params.getAll("reason_code"),
      brand: params.getAll("brand"),
      mode: params.get("mode") ?? "",
      needs_attention: params.get("needs_attention") === "true",
      include_eval: params.get("include_eval") === "true",
      q: params.get("q") ?? "",
    }),
    [params],
  );
  const tab = params.get("tab") === "attention" ? "attention" : "all";
  // Filters live in the URL, so a filtered view is a shareable link and survives reloads.
  const update = useCallback(
    (mutate: (p: URLSearchParams) => void) => {
      const next = new URLSearchParams(params);
      mutate(next);
      setParams(next, { replace: true });
    },
    [params, setParams],
  );
  return { filters, tab, update };
}

type Filters = ReturnType<typeof useFilters>["filters"];

function listQuery(f: Filters, extra: Record<string, string> = {}) {
  return qs({
    state: f.state,
    language: f.language,
    reason_code: f.reason_code,
    brand: f.brand,
    mode: f.mode,
    needs_attention: f.needs_attention ? "true" : undefined,
    include_eval: f.include_eval ? "true" : undefined,
    q: f.q,
    ...extra,
  });
}

export default function InboxPage() {
  const { filters, tab, update } = useFilters();
  const key = listQuery(filters);
  const list = useQuery({
    queryKey: ["conversations", key],
    queryFn: () => api<ListResponse>(`/api/ops/conversations${key}`),
    refetchInterval: 30_000, // a full refresh now and then also drops rows that left the filter
    enabled: tab === "all",
  });
  const attention = useQuery({
    queryKey: ["attention", filters.include_eval],
    queryFn: () => api<{ items: ConversationRow[] }>(`/api/ops/attention${qs({ include_eval: filters.include_eval })}`),
    refetchInterval: POLL_MS,
    enabled: tab === "attention",
  });

  const [rows, setRows] = useState<ConversationRow[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [flash, setFlash] = useState<Set<string>>(new Set());
  const serverTime = useRef<string | null>(null);

  useEffect(() => {
    if (!list.data) return;
    setRows(list.data.items);
    setCursor(list.data.next_cursor);
    serverTime.current = list.data.server_time;
  }, [list.data]);

  // Live updates: every 3 s ask only for rows changed since the last poll (cheap), merge by id.
  useEffect(() => {
    if (tab !== "all") return;
    const timer = window.setInterval(async () => {
      if (document.hidden || !serverTime.current) return; // pause while the tab is hidden
      try {
        const res = await api<ListResponse>(`/api/ops/conversations${listQuery(filters, { updated_since: sinceWithOverlap(serverTime.current) })}`);
        serverTime.current = res.server_time;
        if (res.items.length === 0) return;
        let changed: string[] = [];
        setRows((prev) => {
          const merged = mergeRows(prev, res.items);
          changed = merged.changed;
          return merged.rows;
        });
        if (changed.length) {
          setFlash(new Set(changed));
          window.setTimeout(() => setFlash(new Set()), 1500);
        }
      } catch {
        /* transient: the next tick retries */
      }
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [filters, tab]);

  async function loadMore() {
    if (!cursor) return;
    const res = await api<ListResponse>(`/api/ops/conversations${listQuery(filters, { cursor })}`);
    setRows((prev) => mergeRows(prev, res.items).rows);
    setCursor(res.next_cursor);
  }

  const shown = tab === "attention" ? (attention.data?.items ?? []) : rows;
  const loading = tab === "attention" ? attention.isLoading : list.isLoading;
  const error = tab === "attention" ? attention.error : list.error;

  return (
    <div className="flex gap-5">
      <FilterSidebar facets={list.data?.facets} filters={filters} update={update} />
      <div className="min-w-0 flex-1 space-y-4">
        <MetricsStrip includeEval={filters.include_eval} />
        <div className="flex items-center justify-between gap-3">
          <div role="tablist" aria-label="Inbox view" className="flex gap-1">
            {(["all", "attention"] as const).map((t) => (
              <button
                key={t}
                role="tab"
                type="button"
                aria-selected={tab === t}
                onClick={() => update((p) => (t === "all" ? p.delete("tab") : p.set("tab", t)))}
                className={`rounded-md px-3 py-1.5 text-sm ${tab === t ? "bg-slate-900 text-white" : "bg-white text-slate-700 ring-1 ring-slate-200"}`}
              >
                {t === "all" ? "All" : "Needs human"}
              </button>
            ))}
          </div>
          <input
            type="search"
            aria-label="Search by AWB or conversation id"
            placeholder="Search AWB or conversation id"
            className="input max-w-xs"
            defaultValue={filters.q}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                const v = (e.target as HTMLInputElement).value.trim();
                update((p) => (v ? p.set("q", v) : p.delete("q")));
              }
            }}
          />
        </div>
        {error ? <ErrorBanner error={error} /> : null}
        {loading ? (
          <SkeletonRows />
        ) : shown.length === 0 ? (
          <EmptyState title={tab === "attention" ? "Nobody needs a human right now" : "No conversations match"}>
            {tab === "all" && "Try clearing filters, or start one from “Try as a customer”."}
          </EmptyState>
        ) : (
          <ConversationTable rows={shown} flash={flash} />
        )}
        {tab === "all" && cursor && (
          <button type="button" className="btn-secondary" onClick={loadMore}>
            Load more
          </button>
        )}
      </div>
    </div>
  );
}

function MetricsStrip({ includeEval }: { includeEval: boolean }) {
  // Default "Last 7 days": "Today" is often all zeros early in the day.
  const [range, setRange] = useState<"7d" | "today">("7d");
  const today = istToday();
  const from = range === "7d" ? daysAgo(today, 6) : today;
  const m = useQuery({
    queryKey: ["metrics-strip", includeEval, range, today],
    queryFn: () => api<Metrics>(`/api/ops/metrics${qs({ from, to: today, include_eval: includeEval })}`),
    refetchInterval: 30_000,
  });
  const d = m.data;
  const label = range === "7d" ? "last 7 days" : "today";
  const cards: [string, string, string | undefined][] = [
    [`Contacted ${label}`, d ? String(d.contacted) : "…", d?.definitions.contacted],
    ["Rescued", d ? (d.rescued_pct === null ? "—" : `${d.rescued_pct}%`) : "…", d?.definitions.rescued_pct],
    ["Median time to resolve", d ? minutes(d.time_to_resolve.median_min) : "…", d?.definitions.time_to_resolve],
    ["₹ per rescue", d ? inr(d.llm.cost_per_rescue_inr) : "…", d?.definitions.cost_per_rescue_inr],
    ["Needs attention", d ? String(d.needs_attention_now) : "…", "Conversations waiting for a human right now."],
  ];
  return (
    <section aria-label="Metrics" className="space-y-2">
      <div role="group" aria-label="Metrics range" className="flex gap-1 text-xs">
        {(["7d", "today"] as const).map((r) => (
          <button key={r} type="button" aria-pressed={range === r} onClick={() => setRange(r)} className={`rounded-md px-2 py-1 ${range === r ? "bg-slate-900 text-white" : "ring-1 ring-slate-200"}`}>
            {r === "7d" ? "Last 7 days" : "Today"}
          </button>
        ))}
      </div>
      <div className="grid grid-cols-5 gap-3">
        {cards.map(([label, value, def]) => (
          <div key={label} className="card px-3 py-2">
            <div className="flex items-center text-xs text-slate-500">
              {label}
              {def && <InfoTip text={def} label={`About ${label}`} />}
            </div>
            <div className="mt-0.5 text-lg font-semibold tabular-nums">{value}</div>
          </div>
        ))}
      </div>
    </section>
  );
}

const FACET_TITLES: Record<(typeof MULTI)[number] | "mode", string> = {
  state: "State",
  language: "Language",
  reason_code: "Reason",
  brand: "Brand",
  mode: "Mode",
};

function facetLabel(name: string, value: string): string {
  if (name === "state") return stateLabel(value);
  if (name === "language") return LANGUAGE_LABEL[value] ?? value;
  if (name === "reason_code") return REASON_LABEL[value] ?? value;
  return value;
}

function FilterSidebar({
  facets,
  filters,
  update,
}: {
  facets: Facets | undefined;
  filters: Filters;
  update: (m: (p: URLSearchParams) => void) => void;
}) {
  const toggle = (name: string, value: string) =>
    update((p) => {
      const cur = p.getAll(name);
      p.delete(name);
      const next = cur.includes(value) ? cur.filter((v) => v !== value) : [...cur, value];
      next.forEach((v) => p.append(name, v));
    });
  return (
    <aside aria-label="Filters" className="w-56 shrink-0 space-y-5 text-sm">
      <div className="space-y-2">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={filters.needs_attention}
            onChange={(e) => update((p) => (e.target.checked ? p.set("needs_attention", "true") : p.delete("needs_attention")))}
          />
          Needs attention
          <span className="ml-auto tabular-nums text-slate-500">{facets?.needs_attention.true ?? ""}</span>
        </label>
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={filters.include_eval}
            onChange={(e) => update((p) => (e.target.checked ? p.set("include_eval", "true") : p.delete("include_eval")))}
          />
          Include grader (eval) traffic
        </label>
      </div>
      {MULTI.map((name) => {
        const counts = facets?.[name] ?? {};
        // Keep selected values visible even when the other filters make their count 0.
        const values = [...new Set([...Object.keys(counts), ...filters[name]])].sort();
        return (
          <fieldset key={name}>
            <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">{FACET_TITLES[name]}</legend>
            {values.length === 0 && <p className="text-slate-500">—</p>}
            {values.map((v) => (
              <label key={v} className="flex items-center gap-2 py-0.5">
                <input type="checkbox" checked={filters[name].includes(v)} onChange={() => toggle(name, v)} />
                <span className="truncate">{facetLabel(name, v)}</span>
                <span className="ml-auto tabular-nums text-slate-500">{counts[v] ?? 0}</span>
              </label>
            ))}
          </fieldset>
        );
      })}
      <fieldset>
        <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Mode</legend>
        {(["", "agent", "human"] as const).map((m) => (
          <label key={m || "any"} className="flex items-center gap-2 py-0.5">
            <input type="radio" name="mode" checked={filters.mode === m} onChange={() => update((p) => (m ? p.set("mode", m) : p.delete("mode")))} />
            {m === "" ? "Any" : m === "agent" ? "Agent" : "Human"}
            {m && <span className="ml-auto tabular-nums text-slate-500">{facets?.mode[m] ?? 0}</span>}
          </label>
        ))}
      </fieldset>
    </aside>
  );
}

function ConversationTable({ rows, flash }: { rows: ConversationRow[]; flash: Set<string> }) {
  const navigate = useNavigate();
  return (
    <div className="card overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
          <tr>
            {["AWB", "Brand", "Reason", "Lang", "State", "Mode", "Outcome", "Last message", "Updated"].map((h) => (
              <th key={h} scope="col" className="px-3 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.id}
              data-testid="conversation-row"
              onClick={() => navigate(`/console/c/${r.id}`)}
              className={`cursor-pointer border-b border-slate-100 transition-colors hover:bg-slate-50 ${flash.has(r.id) ? "bg-amber-50" : ""}`}
            >
              <td className="px-3 py-2 font-mono text-xs">
                {/* A real link per row keeps the table keyboard-reachable. */}
                <a href={`/console/c/${r.id}`} onClick={(e) => { e.preventDefault(); navigate(`/console/c/${r.id}`); }} className="hover:underline">
                  {r.awb}
                </a>
                {r.needs_attention && (
                  <span className="ml-1 rounded bg-rose-100 px-1 text-[10px] font-semibold text-rose-700" title={r.attention_reasons.join(", ")}>
                    needs human
                  </span>
                )}
                {r.tenant_kind === "eval" && <span className="ml-1 rounded bg-violet-100 px-1 text-[10px] text-violet-700">eval</span>}
              </td>
              <td className="px-3 py-2">{r.brand}</td>
              <td className="px-3 py-2" title={r.courier_remark ?? undefined}>
                {REASON_LABEL[r.reason_code] ?? r.reason_code}
              </td>
              <td className="px-3 py-2">
                <LanguageBadge lang={r.language} />
              </td>
              <td className="px-3 py-2">
                <StateChip state={r.state} />
              </td>
              <td className="px-3 py-2">
                <ModeBadge mode={r.mode} />
              </td>
              <td className="px-3 py-2 text-slate-600">{r.outcome_type?.replace(/_/g, " ") ?? "—"}</td>
              <td className="max-w-xs truncate px-3 py-2 text-slate-600 font-message">
                {r.last_message_preview ? (
                  <>
                    <span className="text-slate-500">{r.last_message_preview.sender}: </span>
                    {r.last_message_preview.text}
                  </>
                ) : (
                  "—"
                )}
              </td>
              <td className="whitespace-nowrap px-3 py-2 text-slate-500" title={r.updated_at}>
                {relative(r.updated_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
