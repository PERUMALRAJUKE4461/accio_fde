import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ErrorBanner, SkeletonRows } from "../components/Feedback";
import { api } from "../lib/api";

export type Brand = {
  brand: string;
  tone: "friendly" | "formal";
  allowed_actions: string[];
  languages: string[];
  reminder_minutes: number;
  ops_contact: string | null;
  in_pilot: boolean;
};
type BrandList = { brands: Brand[]; all_actions: string[]; all_languages: string[] };

const LANGUAGE_LABEL: Record<string, string> = { en: "English", hinglish: "Hinglish", hi: "Hindi", ta: "Tamil" };

/** Brand settings: changes apply from each customer's next turn (the agent reads them every turn). */
export default function BrandsPage() {
  const list = useQuery({ queryKey: ["brands"], queryFn: () => api<BrandList>("/api/ops/brands") });
  const [selected, setSelected] = useState<string | null>(null);

  if (list.isLoading) return <SkeletonRows />;
  if (list.error) return <ErrorBanner error={list.error} />;
  const { brands, all_actions, all_languages } = list.data!;
  const current = brands.find((b) => b.brand === selected);

  return (
    <div className="grid gap-4 lg:grid-cols-[16rem_1fr]">
      <ul aria-label="Brands" className="card divide-y divide-slate-100">
        {brands.map((b) => (
          <li key={b.brand}>
            <button
              type="button"
              onClick={() => setSelected(b.brand)}
              aria-current={b.brand === selected}
              className={`w-full px-3 py-2 text-left text-sm ${b.brand === selected ? "bg-slate-100 font-semibold" : ""}`}
            >
              {b.brand}
              <span className="ml-2 text-xs text-slate-500">{b.tone}</span>
            </button>
          </li>
        ))}
      </ul>
      {current ? (
        <BrandForm key={current.brand} brand={current} allActions={all_actions} allLanguages={all_languages} />
      ) : (
        <p className="text-sm text-slate-600">Pick a brand to edit its tone, actions and languages.</p>
      )}
    </div>
  );
}

function toggle(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

function BrandForm({ brand, allActions, allLanguages }: { brand: Brand; allActions: string[]; allLanguages: string[] }) {
  const qc = useQueryClient();
  const [form, setForm] = useState({ ...brand, ops_contact: brand.ops_contact ?? "" });
  const save = useMutation({
    mutationFn: () =>
      api<{ changed: string[] }>(`/api/ops/brands/${encodeURIComponent(brand.brand)}`, {
        method: "PUT",
        body: {
          tone: form.tone,
          allowed_actions: form.allowed_actions,
          languages: form.languages,
          reminder_minutes: form.reminder_minutes,
          ops_contact: form.ops_contact,
        },
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["brands"] }),
  });
  // Mirrors the server's rules so the button explains itself; the server still validates.
  const problem =
    form.allowed_actions.length === 0
      ? "Pick at least one action."
      : !form.allowed_actions.includes("opt_out")
        ? "opt_out can't be disabled."
        : form.languages.length === 0
          ? "Pick at least one language."
          : form.reminder_minutes < 5 || form.reminder_minutes > 1440
            ? "Reminder must be 5–1440 minutes."
            : !form.ops_contact.trim()
              ? "Ops contact is required."
              : null;

  return (
    <form
      aria-label={`${brand.brand} settings`}
      className="card space-y-4 p-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem) save.mutate();
      }}
    >
      <h2 className="font-semibold">{brand.brand}</h2>
      <fieldset>
        <legend className="text-sm font-medium">Tone</legend>
        {(["friendly", "formal"] as const).map((t) => (
          <label key={t} className="mr-4 text-sm">
            <input type="radio" name="tone" checked={form.tone === t} onChange={() => setForm({ ...form, tone: t })} /> {t}
          </label>
        ))}
      </fieldset>
      <fieldset>
        <legend className="text-sm font-medium">Allowed actions</legend>
        {allActions.map((a) => (
          <label key={a} className="mr-4 text-sm">
            <input
              type="checkbox"
              checked={form.allowed_actions.includes(a)}
              onChange={() => setForm({ ...form, allowed_actions: toggle(form.allowed_actions, a) })}
            />{" "}
            {a}
          </label>
        ))}
      </fieldset>
      <fieldset>
        <legend className="text-sm font-medium">Languages (the first one is the fallback)</legend>
        {allLanguages.map((l) => (
          <label key={l} className="mr-4 text-sm">
            <input
              type="checkbox"
              checked={form.languages.includes(l)}
              onChange={() => setForm({ ...form, languages: toggle(form.languages, l) })}
            />{" "}
            {LANGUAGE_LABEL[l] ?? l}
          </label>
        ))}
      </fieldset>
      <label className="block text-sm">
        Reminder after (minutes)
        <input
          className="input mt-1 w-32"
          type="number"
          min={5}
          max={1440}
          value={form.reminder_minutes}
          onChange={(e) => setForm({ ...form, reminder_minutes: Number(e.target.value) })}
        />
      </label>
      <label className="block text-sm">
        Ops contact (shown to customers)
        <input className="input mt-1 w-full" value={form.ops_contact} onChange={(e) => setForm({ ...form, ops_contact: e.target.value })} />
      </label>
      {problem && <p className="text-sm text-rose-700">{problem}</p>}
      {save.isError && <ErrorBanner error={save.error} />}
      {save.isSuccess && (
        <p role="status" className="text-sm text-emerald-700">
          {save.data.changed.length ? `Saved: ${save.data.changed.join(", ")}.` : "No changes."} Applies from the customer's next message.
        </p>
      )}
      <button type="submit" className="btn-primary" disabled={!!problem || save.isPending}>
        Save
      </button>
    </form>
  );
}
