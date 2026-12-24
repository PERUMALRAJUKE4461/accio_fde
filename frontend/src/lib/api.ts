// One fetch wrapper for every API call. Same-origin (FastAPI serves the SPA), so the ops session
// cookie rides along; the X-Requested-With header is the console's CSRF proof (see backend auth.py).

export class ApiError extends Error {
  status: number;
  data: unknown;
  reasons: string[];

  constructor(status: number, data: unknown) {
    super(messageFrom(status, data));
    this.status = status;
    this.data = data;
    const r = (data as { reasons?: unknown } | null)?.reasons;
    this.reasons = Array.isArray(r) ? r.map(String) : [];
  }
}

function messageFrom(status: number, data: unknown): string {
  const detail = (data as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && "message" in detail) return String((detail as { message: unknown }).message);
  return `Request failed (${status})`;
}

const OPERATOR_KEY = "ops.operatorName";

export function getOperatorName(): string {
  try {
    return localStorage.getItem(OPERATOR_KEY) ?? "";
  } catch {
    return ""; // storage blocked (private mode): fall back to the server default "ops"
  }
}

export function setOperatorName(name: string): void {
  try {
    localStorage.setItem(OPERATOR_KEY, name);
  } catch {
    /* not critical: attribution falls back to "ops" */
  }
}

type Options = { method?: string; body?: unknown; signal?: AbortSignal };

export async function api<T>(path: string, { method = "GET", body, signal }: Options = {}): Promise<T> {
  const headers: Record<string, string> = { "X-Requested-With": "dellivery-console" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  // HTTP headers must be Latin-1: keep printable ASCII only so a name like "आशा" can't break fetch.
  const operator = getOperatorName().replace(/[^\x20-\x7E]/g, "").trim();
  if (operator) headers["X-Operator-Name"] = operator;
  const res = await fetch(path, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: "include",
    signal,
  });
  const text = await res.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data as T;
}

/** Build a query string, repeating keys for arrays (?state=A&state=B), skipping empty values. */
export function qs(params: Record<string, string | string[] | boolean | number | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "" || v === false) continue;
    if (Array.isArray(v)) v.forEach((x) => sp.append(k, x));
    else sp.append(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}
