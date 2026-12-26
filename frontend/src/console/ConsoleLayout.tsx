import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { SkeletonRows } from "../components/Feedback";
import { api, ApiError, getOperatorName } from "../lib/api";

type Health = { status: string; version: string };

const NAV = [
  ["/console", "Inbox"],
  ["/console/metrics", "Metrics"],
  ["/console/writes", "Writes"],
  ["/console/brands", "Brands"],
] as const;

export default function ConsoleLayout() {
  const navigate = useNavigate();
  const location = useLocation();
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/api/ops/me"), retry: false });
  const health = useQuery({
    queryKey: ["healthz"],
    queryFn: async (): Promise<Health> => (await fetch("/healthz")).json(),
    refetchInterval: 30_000,
  });

  useEffect(() => {
    if (me.error instanceof ApiError && me.error.status === 401) {
      navigate(`/console/login?next=${encodeURIComponent(location.pathname + location.search)}`, { replace: true });
    }
  }, [me.error, navigate, location.pathname, location.search]);

  async function logout() {
    await api("/api/ops/logout", { method: "POST" }).catch(() => undefined);
    qc.clear();
    navigate("/console/login", { replace: true });
  }

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="flex items-center justify-between border-b border-slate-200 bg-white px-5 py-2">
        <div className="flex items-center gap-6">
          <Link to="/console" className="font-semibold">
            Dellivery NDR Rescue
          </Link>
          <nav aria-label="Console" className="flex gap-1 text-sm">
            {NAV.map(([to, label]) => (
              <NavLink
                key={to}
                to={to}
                end={to === "/console"}
                className={({ isActive }) =>
                  `rounded px-2.5 py-1 ${isActive ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"}`
                }
              >
                {label}
              </NavLink>
            ))}
          </nav>
        </div>
        <div className="flex items-center gap-3 text-sm text-slate-500">
          <span>API: {health.data ? `${health.data.status} · v${health.data.version}` : "…"}</span>
          <span aria-label="Signed in as">{getOperatorName() || "ops"}</span>
          <button type="button" className="btn-secondary" onClick={logout}>
            Log out
          </button>
        </div>
      </header>
      <main className="p-5">{me.isSuccess ? <Outlet /> : <SkeletonRows />}</main>
    </div>
  );
}
