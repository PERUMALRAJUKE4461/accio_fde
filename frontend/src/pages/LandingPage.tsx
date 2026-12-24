import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ErrorBanner } from "../components/Feedback";
import { api } from "../lib/api";

const REASONS = [
  ["CUSTOMER_NOT_REACHABLE", "Courier couldn't reach me"],
  ["ADDRESS_ISSUE", "Address issue"],
  ["FUTURE_DELIVERY_REQUESTED", "I asked for a later delivery"],
  ["CUSTOMER_REFUSED", "I refused the parcel"],
  ["COD_NOT_READY", "Cash on delivery wasn't ready"],
] as const;

const LANGUAGES = [
  ["en", "English"],
  ["hi", "हिन्दी"],
  ["hinglish", "Hinglish"],
  ["ta", "தமிழ்"],
] as const;

const SUGGESTIONS: { lang: string; lines: string[] }[] = [
  { lang: "English", lines: ["tomorrow evening", "yes", "STOP"] },
  { lang: "Hinglish", lines: ["parso shaam", "haan sahi hai", "Sorry, 41102 → 411021 hai"] },
  { lang: "हिन्दी", lines: ["कल सुबह", "हाँ"] },
  { lang: "தமிழ்", lines: ["நாளை மாலை", "ஆம்"] },
];

export default function LandingPage() {
  const navigate = useNavigate();
  const [reason, setReason] = useState<string>(REASONS[0][0]);
  const [language, setLanguage] = useState<string>("hinglish");
  const start = useMutation({
    mutationFn: () =>
      api<{ chat_url: string }>("/api/demo/start", { method: "POST", body: { reason_code: reason, language } }),
    onSuccess: (r) => navigate(r.chat_url),
  });

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <main className="mx-auto max-w-4xl px-4 py-12">
        <h1 className="text-2xl font-semibold">Dellivery NDR Rescue</h1>
        <p className="mt-2 max-w-2xl text-slate-600">
          When a delivery fails, an assistant chats with the customer in English, Hindi, Hinglish or Tamil, fixes the
          date, address or payment, and writes it back to the courier system, with a human desk one click away.
        </p>

        <div className="mt-8 grid gap-4 md:grid-cols-2">
          <section className="card p-5" aria-labelledby="ops-title">
            <h2 id="ops-title" className="font-semibold">
              Ops console
            </h2>
            <p className="mt-1 text-sm text-slate-600">
              Live inbox, conversation view with human takeover, operator write-backs and metrics.
            </p>
            <Link to="/console/login" className="btn-primary mt-4">
              Log in to the console
            </Link>
          </section>

          <section className="card p-5" aria-labelledby="try-title">
            <h2 id="try-title" className="font-semibold">
              Try as a customer
            </h2>
            <p className="mt-1 text-sm text-slate-600">We create a test failed delivery and open its chat.</p>
            <form
              className="mt-4 space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                start.mutate();
              }}
            >
              <label className="block text-sm">
                <span className="text-slate-700">What went wrong</span>
                <select className="input mt-1" value={reason} onChange={(e) => setReason(e.target.value)}>
                  {REASONS.map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block text-sm">
                <span className="text-slate-700">Language</span>
                <select className="input mt-1" value={language} onChange={(e) => setLanguage(e.target.value)}>
                  {LANGUAGES.map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              </label>
              {start.isError && <ErrorBanner error={start.error} />}
              <button type="submit" className="btn-primary w-full" disabled={start.isPending}>
                {start.isPending ? "Creating your test delivery…" : "Start chat"}
              </button>
            </form>
          </section>
        </div>

        <section className="card mt-4 p-5" aria-labelledby="how-title">
          <h2 id="how-title" className="font-semibold">
            How to test
          </h2>
          <ul className="mt-3 grid gap-3 text-sm sm:grid-cols-2">
            {SUGGESTIONS.map((s) => (
              <li key={s.lang}>
                <span className="font-medium">{s.lang}:</span>{" "}
                <span className="font-message text-slate-700">{s.lines.map((l) => `“${l}”`).join(" · ")}</span>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-sm text-slate-600">
            Address issue? Send a wrong 5-digit pincode first, then the right 6-digit one. Then open the console to see
            your conversation, its TMS write and the timeline.
          </p>
        </section>
      </main>
    </div>
  );
}
