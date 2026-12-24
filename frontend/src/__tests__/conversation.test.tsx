import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import ConversationPage from "../console/ConversationPage";
import { detail } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";

const ID = "00000000-0000-4000-8000-000000000001";
const URL_ = `/console/c/${ID}`;

function open(d = detail()) {
  server.use(http.get(`/api/ops/conversations/${ID}`, () => HttpResponse.json(d)));
  renderAt(<ConversationPage />, "/console/c/:id", URL_);
}

describe("Conversation view", () => {
  it("renders the transcript with agent template ids and masked contact", async () => {
    open();
    expect(await screen.findByText("Hi, we missed you today.")).toBeInTheDocument();
    expect(screen.getByText(/greet/)).toBeInTheDocument();
    expect(screen.getByText(/\*\*\*\*\*\*0000/)).toBeInTheDocument();
  });

  it("disables the composer in agent mode", async () => {
    open(detail({ mode: "agent", state: "COLLECTING" }));
    const box = await screen.findByLabelText("Message to customer");
    expect(box).toBeDisabled();
    expect(box).toHaveAttribute("placeholder", "Take over to reply");
    expect(screen.getByRole("button", { name: "Take over" })).toBeInTheDocument();
  });

  it("shows guard reasons and keeps the draft when a message is blocked", async () => {
    open();
    server.use(
      http.post(`/api/ops/conversations/${ID}/messages`, () =>
        HttpResponse.json({ detail: "Message blocked by guard", reasons: ["contains a phone number"] }, { status: 422 }),
      ),
    );
    const box = await screen.findByLabelText("Message to customer");
    await userEvent.type(box, "call me on 9999999999");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("contains a phone number")).toBeInTheDocument();
    expect(box).toHaveValue("call me on 9999999999");
  });

  it("offers only valid dates (Sunday skipped) and previews the exact payload", async () => {
    open();
    const date = await screen.findByLabelText("Re-attempt date");
    const options = Array.from((date as HTMLSelectElement).options).map((o) => o.value);
    expect(options).toEqual(["2026-12-25", "2026-12-26", "2026-12-28"]);
    await userEvent.selectOptions(date, "2026-12-28");
    await userEvent.click(screen.getByLabelText("evening"));
    await userEvent.click(screen.getByRole("button", { name: /review & write/i }));
    const pre = await screen.findByTestId("action-payload");
    expect(pre.textContent).toContain("POST /v1/shipments/TESTAWB001/reattempt");
    expect(pre.textContent).toContain('"date": "2026-12-28"');
    expect(pre.textContent).toContain('"slot": "evening"');
  });

  it("rejects a bad pincode before it reaches the server", async () => {
    open();
    await userEvent.selectOptions(await screen.findByLabelText("Action"), "address_update");
    await userEvent.type(screen.getByLabelText("Address line"), "Flat 302, Sector 21");
    await userEvent.type(screen.getByLabelText("Pincode"), "41102");
    expect(screen.getByText(/6 digits/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /review & write/i })).toBeDisabled();
  });
});
