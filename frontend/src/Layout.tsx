import { useQuery } from "@tanstack/react-query";
import { Link, Outlet } from "react-router-dom";

type Health = { status: string; db: string; version: string; eval_hooks_enabled: boolean };

export default function Layout() {
  // Small live health badge: proves the frontend <-> API wiring works end to end.
  const health = useQuery({
    queryKey: ["healthz"],
    queryFn: async (): Promise<Health> => (await fetch("/healthz")).json(),
    refetchInterval: 30_000,
  });

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="flex items-center justify-between border-b bg-white px-6 py-3">
        <Link to="/console" className="font-semibold">
          Dellivery NDR Rescue
        </Link>
        <span className="text-sm text-slate-500">
          API: {health.data ? `${health.data.status} · v${health.data.version}` : "…"}
        </span>
      </header>
      <main className="p-6">
        <Outlet />
      </main>
    </div>
  );
}
