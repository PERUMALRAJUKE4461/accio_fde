import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import InboxPage from "../console/InboxPage";
import { listResponse, metrics, row } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";

function handlers(seen: URL[] = []) {
  server.use(
    http.get("/api/ops/conversations", ({ request }) => {
      seen.push(new URL(request.url));
      return HttpResponse.json(listResponse([row(2), row(1, { needs_attention: true, attention_reasons: ["handed_to_ops"], mode: "human" })]));
    }),
    http.get("/api/ops/attention", () => HttpResponse.json({ items: [row(1, { needs_attention: true, attention_reasons: ["handed_to_ops"] })] })),
    http.get("/api/ops/metrics", () => HttpResponse.json(metrics())),
  );
}

describe("Inbox", () => {
  it("lists conversations with previews and a metrics strip", async () => {
    handlers();
    renderAt(<InboxPage />, "/console", "/console");
    const rows = await screen.findAllByTestId("conversation-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("TESTAWB002")).toBeInTheDocument();
    expect(screen.getByText(/hello 1/)).toBeInTheDocument();
    expect(await screen.findByLabelText("Metrics")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Last 7 days" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Contacted last 7 days")).toBeInTheDocument();
  });

  it("sends URL filters to the API", async () => {
    const seen: URL[] = [];
    handlers(seen);
    renderAt(<InboxPage />, "/console", "/console?language=hi&needs_attention=true");
    await screen.findAllByTestId("conversation-row");
    const q = seen[0].searchParams;
    expect(q.getAll("language")).toEqual(["hi"]);
    expect(q.get("needs_attention")).toBe("true");
  });

  it("switches to the attention queue", async () => {
    handlers();
    renderAt(<InboxPage />, "/console", "/console");
    await screen.findAllByTestId("conversation-row");
    await userEvent.click(screen.getByRole("tab", { name: /needs human/i }));
    const rows = await screen.findAllByTestId("conversation-row");
    expect(rows).toHaveLength(1);
  });

  it("shows an error banner when the API fails", async () => {
    server.use(
      http.get("/api/ops/conversations", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
      http.get("/api/ops/metrics", () => HttpResponse.json(metrics())),
    );
    renderAt(<InboxPage />, "/console", "/console");
    expect(await screen.findByRole("alert")).toHaveTextContent(/boom/);
  });
});
