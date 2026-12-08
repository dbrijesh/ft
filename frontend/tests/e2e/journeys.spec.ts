import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectPageOk, signIn, watchErrors } from "./helpers";

const SAMPLES = path.resolve(process.cwd(), "../samples");

test("send a payables file, review the mapping, confirm it, then operations see it", async ({ page }) => {
  const errors = watchErrors(page);
  await signIn(page, "acme.files");
  await page.goto("/sft/send");
  await page.getByLabel("Mailbox").selectOption({ label: "Payments" });
  await page.getByLabel("Mapping profile").selectOption({ label: "ERP accounts payable (CSV)" });
  await page.locator("#sft-files").setInputFiles(path.join(SAMPLES, "ap_vendor_payments.csv"));
  await page.getByRole("button", { name: "Check and upload" }).click();
  const review = page.getByRole("button", { name: "Review and confirm" });
  const again = page.getByRole("button", { name: "Upload anyway" });
  await expect(review.or(again)).toBeVisible();
  if (await again.isVisible()) await again.click(); // the same sample was sent by an earlier run: duplicate check fires first
  await review.click();
  await expectPageOk(page, "transfer detail");
  await expect(page.getByText("Rows read")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm and send to the bank" })).toBeEnabled({ timeout: 20_000 });
  await page.getByRole("button", { name: "Confirm and send to the bank" }).click();
  await expect(page.getByRole("status").or(page.getByRole("alert")).first()).toBeVisible();
  await page.goto("/sft/transfers");
  await expect(page.getByText("ap_vendor_payments.csv").first()).toBeVisible();
  expect(errors).toEqual([]);

  await page.context().clearCookies();
  await signIn(page, "ops1");
  await page.goto("/ops/file-loads");
  await page.getByText("ap_vendor_payments.csv").first().click();
  await expectPageOk(page, "mapping run");
  await expect(page.getByText("Accepted", { exact: true }).first()).toBeVisible();
});

test("a small book transfer needs no approval", async ({ page }) => {
  const errors = watchErrors(page);
  await signIn(page, "acme.maker");
  await page.goto("/payments/new");
  await page.getByRole("button", { name: /^Book transfer/ }).click();
  await page.getByLabel("Pay from").selectOption({ index: 1 });
  await page.getByLabel("Transfer to").selectOption({ index: 1 });
  await page.getByLabel("Amount").fill("1250.00");
  await page.getByLabel("Amount").blur();
  await page.getByRole("button", { name: "Review" }).click();
  await expect(page.getByRole("heading", { name: "Check and send" })).toBeVisible();
  await expect(page.getByText("1,250.00").first()).toBeVisible();
  await page.getByRole("button", { name: "Send for approval" }).click();
  await expect(page).toHaveURL(/\/payments\/[0-9a-f-]+$/);
  await expect(page.getByText("Approved").first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("a maker sends a domestic wire and an approver approves it", async ({ page }) => {
  const errors = watchErrors(page);
  await signIn(page, "acme.maker");
  await page.goto("/payments/new");
  await page.getByRole("button", { name: /^Domestic wire/ }).click();
  await page.getByLabel("Pay from").selectOption({ index: 1 });
  await page.getByLabel("Saved beneficiary").selectOption({ index: 1 });
  await page.getByLabel("Amount").fill("4200.00");
  await page.getByLabel("Amount").blur();
  await page.getByRole("button", { name: "Review" }).click();
  await expect(page.getByRole("heading", { name: "Check and send" })).toBeVisible();
  const ack = page.getByLabel("I checked it and want to send this payment anyway");
  if (await ack.count()) await ack.check();
  await page.getByRole("button", { name: "Send for approval" }).click();
  await expect(page).toHaveURL(/\/payments\/[0-9a-f-]+$/);
  const ref = (await page.getByRole("heading", { level: 1 }).textContent())!.trim().split(" ").pop()!;
  await expect(page.getByText("Pending approval").first()).toBeVisible();
  expect(errors).toEqual([]);

  await page.context().clearCookies();
  await signIn(page, "acme.approver");
  await page.goto("/approvals");
  await page.getByText(ref).first().click();
  await page.getByRole("button", { name: "Approve", exact: true }).last().click();
  await page.goto("/payments");
  await page.getByLabel("Search").fill(ref);
  await expect(page.locator("tbody tr").first()).toContainText(ref);
  await expect(page.locator("tbody tr").first()).not.toContainText("Pending approval");
  expect(errors).toEqual([]);
});
