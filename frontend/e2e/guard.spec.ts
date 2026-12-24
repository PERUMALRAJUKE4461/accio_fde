import { expect, test } from "@playwright/test";
import { login, startDemo } from "./helpers";

// Guard journey: an operator message that promises a refund is blocked, the draft is kept, nothing reaches the customer.
test("guard blocks an unsafe operator message", async ({ page, request }) => {
  const demo = await startDemo(request);
  await login(page, `/console/c/${demo.conversation_id}`);
  await page.getByRole("button", { name: "Take over" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Take over" }).click();

  const unsafe = "Sorry! We will give you a full refund and a 50% discount.";
  const box = page.getByLabel("Message to customer");
  await box.fill(unsafe);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("alert")).toContainText(/Not sent/);
  await expect(box).toHaveValue(unsafe);

  const chat = await page.context().newPage();
  await chat.goto(demo.chat_url);
  await expect(chat.getByTestId("bubble-agent").first()).toBeVisible();
  await expect(chat.getByText(/full refund/)).toHaveCount(0);
});
