import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import ChatPage, { mergeMessages } from "../pages/ChatPage";
import type { ChatMessage } from "../lib/types";
import { renderAt } from "../test/render";
import { server } from "../test/server";

const greet: ChatMessage = { id: 1, sender: "agent", text: "Namaste! Delivery kab karein?", created_at: "2026-12-23T05:00:00Z" };

function chat(state = "COLLECTING", with_team = false) {
  let stored: ChatMessage[] = [greet];
  server.use(
    http.get("/api/chat/tok", () => HttpResponse.json({ brand: "TestBrand", awb_masked: "••••0001", language: "hinglish", state, with_team, messages: stored })),
    http.get("/api/chat/tok/messages", ({ request }) => {
      const after = Number(new URL(request.url).searchParams.get("after") ?? 0);
      return HttpResponse.json({ state, with_team, messages: stored.filter((m) => m.id > after) });
    }),
    http.post("/api/chat/tok/messages", async ({ request }) => {
      const { text } = (await request.json()) as { text: string };
      stored = [
        ...stored,
        { id: 2, sender: "customer", text, created_at: "2026-12-23T05:01:00Z" },
        { id: 3, sender: "agent", text: "Kal subah theek hai?", created_at: "2026-12-23T05:01:01Z" },
      ];
      return HttpResponse.json({ messages: [{ sender: "agent", text: "Kal subah theek hai?" }] });
    }),
  );
  renderAt(<ChatPage />, "/chat/:token", "/chat/tok");
}

describe("Customer chat", () => {
  it("shows the brand header, masked AWB and history", async () => {
    chat();
    expect(await screen.findByText("TestBrand Delivery Help")).toBeInTheDocument();
    expect(screen.getByText(/••••0001/)).toBeInTheDocument();
    expect(screen.getByText(greet.text)).toBeInTheDocument();
  });

  it("sends with Enter and shows the reply once", async () => {
    chat();
    const box = await screen.findByLabelText("Type a message");
    await screen.findByText(greet.text);
    await userEvent.type(box, "kal{Enter}");
    expect(await screen.findByText("Kal subah theek hai?")).toBeInTheDocument();
    expect(screen.getAllByTestId("bubble-customer")).toHaveLength(1);
    expect(screen.queryByTestId("bubble-pending")).not.toBeInTheDocument();
  });

  it("keeps the cursor in the message box on load and after sending", async () => {
    chat();
    const box = await screen.findByLabelText("Type a message");
    await screen.findByText(greet.text);
    expect(box).toHaveFocus();
    await userEvent.type(box, "kal{Enter}");
    await screen.findByText("Kal subah theek hai?");
    expect(box).toHaveFocus();
    expect(box).toHaveValue("");
  });

  it("Shift+Enter adds a newline instead of sending", async () => {
    chat();
    const box = await screen.findByLabelText("Type a message");
    await screen.findByText(greet.text);
    await userEvent.type(box, "line one{Shift>}{Enter}{/Shift}line two");
    expect(box).toHaveValue("line one\nline two");
  });

  it("disables the composer after opt-out", async () => {
    chat("OPTED_OUT");
    expect(await screen.findByText(/You have opted out/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Type a message")).not.toBeInTheDocument();
  });

  it("says the team will reply when a person owns the chat", async () => {
    chat("RESOLVED", true);
    expect(await screen.findByText(/A member of our delivery team will reply here/)).toBeInTheDocument();
    expect(screen.queryByText(/This request is complete/)).not.toBeInTheDocument();
  });

  it("shows a retry when sending fails", async () => {
    chat();
    server.use(http.post("/api/chat/tok/messages", () => HttpResponse.error()));
    const box = await screen.findByLabelText("Type a message");
    await screen.findByText(greet.text);
    await userEvent.type(box, "hello{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(/not sent/i);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("mergeMessages dedupes by id", () => {
    const b = { ...greet, id: 2 };
    expect(mergeMessages([greet], [greet, b]).map((m) => m.id)).toEqual([1, 2]);
  });
});
