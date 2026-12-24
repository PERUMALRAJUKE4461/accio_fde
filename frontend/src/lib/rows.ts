import type { ConversationRow } from "./types";

/** Merge polled rows into the list: replace by id, add new ones, newest activity first.
 *  Returns the merged list and the ids whose updated_at actually changed (to highlight). */
export function mergeRows(prev: ConversationRow[], incoming: ConversationRow[]): { rows: ConversationRow[]; changed: string[] } {
  const byId = new Map(prev.map((r) => [r.id, r]));
  const changed: string[] = [];
  for (const r of incoming) {
    const old = byId.get(r.id);
    if (!old || old.updated_at !== r.updated_at) changed.push(r.id);
    byId.set(r.id, r);
  }
  const rows = [...byId.values()].sort((a, b) =>
    a.updated_at === b.updated_at ? (a.id < b.id ? 1 : -1) : a.updated_at < b.updated_at ? 1 : -1,
  );
  return { rows, changed };
}

/** The poll asks for rows changed since the last server_time MINUS this overlap: updated_at is the
 *  writing transaction's start time, so a commit can land slightly "in the past". Duplicates are
 *  harmless because mergeRows replaces by id. */
export const POLL_OVERLAP_MS = 5000;

export function sinceWithOverlap(serverTime: string): string {
  return new Date(Date.parse(serverTime) - POLL_OVERLAP_MS).toISOString();
}
