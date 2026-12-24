import { expect, test } from "@playwright/test";
import { expectAccessible, say, SHOTS } from "./helpers";

// Grader journey: landing → "Try as a customer" → full rescue in the WhatsApp-style chat (phone viewport).
test("customer rescues a delivery through the demo chat", async ({ page }) => {
  await page.goto("/");
  await expectAccessible(page);
  await page.getByLabel("What went wrong").selectOption("CUSTOMER_NOT_REACHABLE");
  await page.getByLabel("Language").selectOption("en");
  await page.getByRole("button", { name: /start chat/i }).click();
  await page.waitForURL(/\/chat\//);

  await expect(page.getByRole("heading", { name: /Delivery Help/ })).toBeVisible();
  await expect(page.getByTestId("bubble-agent").first()).toBeVisible();
  await expectAccessible(page);

  await say(page, "Please deliver tomorrow evening");
  await say(page, "yes");
  await expect(page.getByTestId("bubble-agent").last()).toContainText(/(scheduled|booked|confirmed|done)/i);
  await page.screenshot({ path: `${SHOTS}/chat-mobile.png` });
});
