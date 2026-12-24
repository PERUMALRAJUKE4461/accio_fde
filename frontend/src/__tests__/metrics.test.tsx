import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import MetricsPage from "../console/MetricsPage";
import { metrics } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";

describe("Metrics page", () => {
  it("renders headline numbers, funnel and the upper-bound caveat", async () => {
    const seen: URL[] = [];
    server.use(
      http.get("/api/ops/metrics", ({ request }) => {
        seen.push(new URL(request.url));
        return HttpResponse.json(metrics());
      }),
    );
    renderAt(<MetricsPage />, "/console/metrics", "/console/metrics");
    expect(await screen.findByText("5 · 50%")).toBeInTheDocument();
    expect(screen.getByText(/₹750/)).toBeInTheDocument();
    expect(screen.getByLabelText("Funnel")).toHaveTextContent("ingested11");

    await userEvent.hover(screen.getByLabelText("About Est. RTO cost avoided"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Rescued ≠ delivered");

    await userEvent.click(screen.getByLabelText(/include grader/i));
    await screen.findByText("5 · 50%");
    expect(seen.at(-1)!.searchParams.get("include_eval")).toBe("true");
  });

  it("shows the API error", async () => {
    server.use(http.get("/api/ops/metrics", () => HttpResponse.json({ detail: "to must be on or after from" }, { status: 422 })));
    renderAt(<MetricsPage />, "/console/metrics", "/console/metrics");
    expect(await screen.findByRole("alert")).toHaveTextContent(/after from/);
  });
});
