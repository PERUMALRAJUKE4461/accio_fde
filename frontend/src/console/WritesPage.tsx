import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState, ErrorBanner, SkeletonRows } from "../components/Feedback";
import { WriteChip } from "../components/StatusChip";
import { api, qs } from "../lib/api";
import { formatIST } from "../lib/format";
import type { WriteRow } from "../lib/types";

type Stats = { by_status: Record<string, number>; verified_ratio: number | null; mean_attempts: number | null };
const STATUSES = ["", "pending", "in_flight", "succeeded", "verified", "failed", "abandoned"];

export default function WritesPage() {
  const qc = useQueryClient();
  const [status, setStatus] = useState("");
  const writes = useQuery({
    queryKey: ["writes", status],
    queryFn: () => api<{ writes: WriteRow[] }>(`/api/ops/writes${qs({ status })}`),
    refetchInterval: 5000,
  });
  const stats = useQuery({ queryKey: ["writes-stats"], queryFn: () => api<Stats>("/api/ops/writes/stats"), refetchInterval: 5000 });
  const retry = useMutation({
    mutationFn: (id: string) => api(`/api/ops/writes/${id}/retry`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["writes"] }),
  });

  return (
    <div className="space-y-4">
      <section aria-label="Outbox stats" className="grid grid-cols-4 gap-3 lg:grid-cols-8">
        {Object.entries(stats.data?.by_status ?? {}).map(([k, v]) => (
          <div key={k} className="card px-3 py-2">
            <div className="text-xs text-slate-500">{k.replace("_", " ")}</div>
            <div className="text-lg font-semibold tabular-nums">{v}</div>
          </div>
        ))}
        <div className="card px-3 py-2">
          <div className="text-xs text-slate-500">verified share</div>
          <div className="text-lg font-semibold tabular-nums">{stats.data?.verified_ratio !== null && stats.data ? `${Math.round(stats.data.verified_ratio! * 100)}%` : "—"}</div>
        </div>
        <div className="card px-3 py-2">
          <div className="text-xs text-slate-500">mean attempts</div>
          <div className="text-lg font-semibold tabular-nums">{stats.data?.mean_attempts ?? "—"}</div>
        </div>
      </section>
      <label className="flex items-center gap-2 text-sm">
        Status
        <select className="input w-48" value={status} onChange={(e) => setStatus(e.target.value)}>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s || "All"}
            </option>
          ))}
        </select>
      </label>
      {retry.isError && <ErrorBanner error={retry.error} />}
      {writes.isLoading ? (
        <SkeletonRows />
      ) : writes.error ? (
        <ErrorBanner error={writes.error} />
      ) : writes.data!.writes.length === 0 ? (
        <EmptyState title="No writes" />
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b bg-slate-50 text-xs uppercase text-slate-500">
              <tr>
                {["Created", "AWB", "Action", "Status", "Attempts", "Payload", "Key", "Last error", ""].map((h) => (
                  <th key={h} scope="col" className="px-3 py-2 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {writes.data!.writes.map((w) => (
                <tr key={w.id} className="border-b border-slate-100">
                  <td className="whitespace-nowrap px-3 py-2">{formatIST(w.created_at)}</td>
                  <td className="px-3 py-2 font-mono text-xs">
                    {w.conversation_id ? <Link className="hover:underline" to={`/console/c/${w.conversation_id}`}>{w.awb}</Link> : w.awb}
                  </td>
                  <td className="px-3 py-2">{w.action.replace(/_/g, " ")}</td>
                  <td className="px-3 py-2">
                    <WriteChip status={w.status} /> {w.ambiguous && <span className="text-xs text-amber-700">ambiguous</span>}
                  </td>
                  <td className="px-3 py-2 tabular-nums">{w.attempts}</td>
                  <td className="max-w-[16rem] truncate px-3 py-2 font-mono text-xs">{JSON.stringify(w.payload)}</td>
                  <td className="px-3 py-2 font-mono text-xs">{w.key_prefix}…</td>
                  <td className="max-w-[14rem] truncate px-3 py-2 text-xs text-rose-700">{w.last_error ?? ""}</td>
                  <td className="px-3 py-2">
                    {(w.status === "failed" || w.status === "abandoned") && (
                      <button type="button" className="btn-secondary" onClick={() => retry.mutate(w.id)} disabled={retry.isPending}>
                        Retry
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
