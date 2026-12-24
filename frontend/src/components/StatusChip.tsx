// Status is always written out in text; colour only reinforces it (never the only signal).

const STATE_STYLE: Record<string, string> = {
  NEW: "bg-slate-100 text-slate-700 ring-slate-300",
  GREETED: "bg-sky-50 text-sky-800 ring-sky-200",
  COLLECTING: "bg-sky-50 text-sky-800 ring-sky-200",
  CONFIRMING: "bg-indigo-50 text-indigo-800 ring-indigo-200",
  WRITING: "bg-blue-50 text-blue-800 ring-blue-200",
  RESOLVED: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  CLOSED_REFUSED: "bg-rose-50 text-rose-800 ring-rose-200",
  CLOSED_ABUSE: "bg-rose-50 text-rose-800 ring-rose-200",
  OPTED_OUT: "bg-zinc-100 text-zinc-700 ring-zinc-300",
  SUPPRESSED: "bg-zinc-100 text-zinc-700 ring-zinc-300",
  NO_RESPONSE: "bg-amber-50 text-amber-800 ring-amber-200",
  HUMAN: "bg-orange-50 text-orange-800 ring-orange-200",
};

const WRITE_STYLE: Record<string, string> = {
  pending: "bg-blue-50 text-blue-800 ring-blue-200",
  in_flight: "bg-blue-50 text-blue-800 ring-blue-200",
  succeeded: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  verified: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  failed: "bg-rose-50 text-rose-800 ring-rose-200",
  abandoned: "bg-rose-50 text-rose-800 ring-rose-200",
};

const BASE = "inline-flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset";

export function stateLabel(state: string): string {
  return state.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
}

export function StateChip({ state }: { state: string }) {
  return <span className={`${BASE} ${STATE_STYLE[state] ?? STATE_STYLE.NEW}`}>{stateLabel(state)}</span>;
}

export function WriteChip({ status }: { status: string }) {
  return <span className={`${BASE} ${WRITE_STYLE[status] ?? WRITE_STYLE.pending}`}>{status.replace("_", " ")}</span>;
}

export function ModeBadge({ mode }: { mode: "agent" | "human" }) {
  return mode === "human" ? (
    <span className={`${BASE} bg-orange-50 text-orange-800 ring-orange-200`}>
      <span aria-hidden>👤</span> Human
    </span>
  ) : (
    <span className={`${BASE} bg-slate-50 text-slate-700 ring-slate-200`}>
      <span aria-hidden>🤖</span> Agent
    </span>
  );
}

export function LanguageBadge({ lang }: { lang: string | null }) {
  return <span className={`${BASE} bg-white text-slate-700 ring-slate-200 uppercase`}>{lang ?? "?"}</span>;
}
