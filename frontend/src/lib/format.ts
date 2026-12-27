// Display formatting. Everything human-facing is IST (the desk and the customers are in India);
// the API sends UTC ISO timestamps.

const IST = "Asia/Kolkata";

function parts(iso: string, opts: Intl.DateTimeFormatOptions): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of new Intl.DateTimeFormat("en-IN", { timeZone: IST, ...opts }).formatToParts(new Date(iso))) {
    out[p.type] = p.value;
  }
  return out;
}

/** "23 Dec, 6:42 PM" */
export function formatIST(iso: string | null | undefined): string {
  if (!iso) return "—";
  const p = parts(iso, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", hour12: true });
  return `${p.day} ${p.month}, ${p.hour}:${p.minute} ${(p.dayPeriod ?? "").toUpperCase()}`;
}

/** "6:42 PM" */
export function timeIST(iso: string): string {
  const p = parts(iso, { hour: "numeric", minute: "2-digit", hour12: true });
  return `${p.hour}:${p.minute} ${(p.dayPeriod ?? "").toUpperCase()}`;
}

/** IST calendar day key, e.g. "2026-12-23" (for chat date separators). */
export function dayKeyIST(iso: string): string {
  const p = parts(iso, { year: "numeric", month: "2-digit", day: "2-digit" });
  return `${p.year}-${p.month}-${p.day}`;
}

/** "Today", "Yesterday" or "21 Dec 2026". */
export function dayLabelIST(iso: string, now: Date = new Date()): string {
  const key = dayKeyIST(iso);
  if (key === dayKeyIST(now.toISOString())) return "Today";
  if (key === dayKeyIST(new Date(now.getTime() - 86_400_000).toISOString())) return "Yesterday";
  const p = parts(iso, { day: "numeric", month: "short", year: "numeric" });
  return `${p.day} ${p.month} ${p.year}`;
}

/** "just now", "3 min ago", "2 h ago", "4 d ago". */
export function relative(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "—";
  const s = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86_400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86_400)} d ago`;
}

/** "₹1,234.5" */
export function inr(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

export function minutes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return n >= 90 ? `${(n / 60).toFixed(1)} h` : `${Math.round(n)} min`;
}

export const LANGUAGE_LABEL: Record<string, string> = { en: "English", hi: "हिन्दी", hinglish: "Hinglish", ta: "தமிழ்" };

export const REASON_LABEL: Record<string, string> = {
  CUSTOMER_NOT_REACHABLE: "Not reachable",
  ADDRESS_ISSUE: "Address issue",
  FUTURE_DELIVERY_REQUESTED: "Future delivery",
  CUSTOMER_REFUSED: "Refused",
  COD_NOT_READY: "COD not ready",
};

export function istToday(): string {
  // en-CA formats as YYYY-MM-DD.
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
}

export function daysAgo(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - n);
  return d.toISOString().slice(0, 10);
}
