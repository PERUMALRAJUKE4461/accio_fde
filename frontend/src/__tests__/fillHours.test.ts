import { describe, expect, it } from "vitest";
import { fillHours } from "../console/MetricsPage";

describe("fillHours", () => {
  it("fills quiet hours with zeros so the chart does not draw across them", () => {
    const out = fillHours([
      { hour_ist: "2026-12-26T08:00", contacted: 25, resolved: 0 },
      { hour_ist: "2026-12-26T10:00", contacted: 51, resolved: 2 },
    ]);
    expect(out.map((h) => [h.hour, h.contacted, h.resolved])).toEqual([
      ["12-26 08:00", 25, 0],
      ["12-26 09:00", 0, 0],
      ["12-26 10:00", 51, 2],
    ]);
  });

  it("crosses midnight and handles empty input", () => {
    expect(fillHours([])).toEqual([]);
    const out = fillHours([
      { hour_ist: "2026-12-26T23:00", contacted: 1, resolved: 0 },
      { hour_ist: "2026-12-27T01:00", contacted: 1, resolved: 0 },
    ]);
    expect(out.map((h) => h.hour)).toEqual(["12-26 23:00", "12-27 00:00", "12-27 01:00"]);
  });
});
