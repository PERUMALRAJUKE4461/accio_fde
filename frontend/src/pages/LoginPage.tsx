import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ErrorBanner } from "../components/Feedback";
import { api, getOperatorName, setOperatorName } from "../lib/api";

export default function LoginPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [password, setPassword] = useState("");
  const [name, setName] = useState(getOperatorName());
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/api/ops/login", { method: "POST", body: { password } });
      setOperatorName(name.trim());
      const next = params.get("next");
      // Only same-site paths: never redirect to an absolute URL from the query string.
      navigate(next && next.startsWith("/console") ? next : "/console", { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-6" aria-labelledby="login-title">
        <h1 id="login-title" className="text-lg font-semibold">
          Ops console
        </h1>
        <label className="block text-sm">
          <span className="text-slate-700">Your name (shown on actions you take)</span>
          <input className="input mt-1" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} placeholder="e.g. Asha" />
        </label>
        <label className="block text-sm">
          <span className="text-slate-700">Password</span>
          <input className="input mt-1" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        </label>
        {error !== null && <ErrorBanner error={error} />}
        <button type="submit" className="btn-primary w-full" disabled={busy || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
