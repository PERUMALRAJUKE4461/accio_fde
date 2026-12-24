import { expect, test } from "@playwright/test";
import { expectAccessible, login, SHOTS, startDemo } from "./helpers";

// Ops journey: login → inbox → conversation → take over → message the customer → write a re-attempt → metrics.
test("operator takes over and schedules a re-attempt", async ({ page, request }) => {
  const demo = await startDemo(request);
  await login(page);
  await expect(page.getByTestId("conversation-row").first()).toBeVisible();
  await expectAccessible(page);
  await page.screenshot({ path: `${SHOTS}/console-inbox.png`, fullPage: true });

  await page.goto(`/console/c/${demo.conversation_id}`);
  await expect(page.getByLabel("Message to customer")).toBeDisabled();
  await page.getByRole("button", { name: "Take over" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Take over" }).click();
  await expect(page.getByLabel("Message to customer")).toBeEnabled();

  await page.getByLabel("Message to customer").fill("Hi, this is the delivery team. I'll book your re-attempt now.");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/I'll book your re-attempt now/)).toBeVisible();

  // The customer sees the operator's message in their chat.
  const chat = await page.context().newPage();
  await chat.goto(demo.chat_url);
  await expect(chat.getByText(/I'll book your re-attempt now/)).toBeVisible();
  await chat.close();

  await page.getByRole("combobox", { name: "Action", exact: true }).selectOption("reattempt");
  await page.getByLabel("morning").check();
  await page.getByRole("button", { name: /review & write/i }).click();
  await expect(page.getByTestId("action-payload")).toContainText("/reattempt");
  await page.screenshot({ path: `${SHOTS}/console-action-confirm.png`, fullPage: true });
  await page.getByRole("dialog").getByRole("button", { name: "Write" }).click();
  await expect(page.getByText(/Done: the TMS/)).toBeVisible();
  await expectAccessible(page);
  await page.screenshot({ path: `${SHOTS}/console-conversation.png`, fullPage: true });

  await page.getByRole("link", { name: "Metrics" }).click();
  await expect(page.getByText("Contacted").first()).toBeVisible();
  await expectAccessible(page);
  await page.screenshot({ path: `${SHOTS}/console-metrics.png`, fullPage: true });
});
