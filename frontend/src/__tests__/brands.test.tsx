import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import BrandsPage, { type Brand } from "../console/BrandsPage";
import { renderAt } from "../test/render";
import { server } from "../test/server";

const plum: Brand = {
  brand: "Plum",
  tone: "friendly",
  allowed_actions: ["address_update", "opt_out", "prepaid", "reattempt", "rto"],
  languages: ["en", "hinglish", "hi", "ta"],
  reminder_minutes: 30,
  ops_contact: "Dellivery NDR desk (in-app chat)",
  in_pilot: true,
};

function brands() {
  const puts: unknown[] = [];
  server.use(
    http.get("/api/ops/brands", () =>
      HttpResponse.json({
        brands: [plum],
        all_actions: ["reattempt", "address_update", "prepaid", "rto", "opt_out"],
        all_languages: ["en", "hi", "hinglish", "ta"],
      }),
    ),
    http.put("/api/ops/brands/Plum", async ({ request }) => {
      puts.push(await request.json());
      return HttpResponse.json({ brand: plum, changed: ["allowed_actions", "tone"] });
    }),
  );
  renderAt(<BrandsPage />, "/console/brands", "/console/brands");
  return puts;
}

describe("Brands page", () => {
  it("edits tone and allowed actions and sends them with PUT", async () => {
    const puts = brands();
    await userEvent.click(await screen.findByRole("button", { name: /Plum/ }));
    await userEvent.click(screen.getByLabelText("formal"));
    await userEvent.click(screen.getByLabelText("prepaid"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/Saved: allowed_actions, tone/)).toBeInTheDocument();
    expect(puts).toEqual([
      {
        tone: "formal",
        allowed_actions: ["address_update", "opt_out", "reattempt", "rto"],
        languages: ["en", "hinglish", "hi", "ta"],
        reminder_minutes: 30,
        ops_contact: "Dellivery NDR desk (in-app chat)",
      },
    ]);
  });

  it("blocks saving without a language or with opt_out disabled", async () => {
    brands();
    await userEvent.click(await screen.findByRole("button", { name: /Plum/ }));
    await userEvent.click(screen.getByLabelText("opt_out"));
    expect(screen.getByText("opt_out can't be disabled.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.click(screen.getByLabelText("opt_out"));
    for (const l of ["English", "Hinglish", "Hindi", "Tamil"]) await userEvent.click(screen.getByLabelText(l));
    expect(screen.getByText("Pick at least one language.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });
});
