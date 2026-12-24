import AxeBuilder from "@axe-core/playwright";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const OPS_PASSWORD = process.env.E2E_OPS_PASSWORD ?? "localdev";
export const SHOTS = "../docs/screenshots";

/** Fail on serious/critical WCAG A/AA violations only (minor ones are reported by axe but not blocking). */
export async function expectAccessible(page: Page) {
  const res = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  const bad = res.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  const report = bad.flatMap((v) => v.nodes.map((n) => `${v.id}: ${n.target.join(" ")} ${n.any[0]?.message ?? ""}`));
  expect(report).toEqual([]);
}

export async function startDemo(request: APIRequestContext, reason = "CUSTOMER_NOT_REACHABLE", language = "en") {
  const res = await request.post("/api/demo/start", { data: { reason_code: reason, language } });
  expect(res.ok(), await res.text()).toBeTruthy();
  return (await res.json()) as { chat_url: string; conversation_id: string };
}

export async function login(page: Page, next = "/console") {
  await page.goto(`/console/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel("Your name").fill("E2E Ops");
  await page.getByLabel("Password").fill(OPS_PASSWORD);
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL((u) => u.pathname.startsWith(next));
}

export async function say(page: Page, text: string) {
  const before = await page.getByTestId("bubble-agent").count();
  await page.getByLabel("Type a message").fill(text);
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("bubble-agent")).toHaveCount(before + 1);
}
