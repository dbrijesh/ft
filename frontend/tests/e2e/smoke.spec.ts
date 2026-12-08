import { expect, test } from "@playwright/test";
import { expectPageOk, signIn, watchErrors } from "./helpers";

// Each role opens the pages it is entitled to. Every page must render its heading, load its data, and not show "no access".
const ACCESS: Record<string, string[]> = {
  "acme.admin": ["/history", "/dashboard", "/approvals", "/admin/users", "/admin/users/new", "/admin/user-approvals", "/admin/roles", "/admin/limits",
    "/admin/company", "/settings/profile", "/settings/subscriptions", "/settings/vault", "/settings/devices", "/payables/files", "/payables/acks", "/moving"],
  "acme.maker": ["/payments", "/payments/new", "/payments/imports", "/payments/templates", "/payments/beneficiaries", "/payments/company-maps",
    "/positive-pay/issues", "/positive-pay/exceptions", "/mapping/profiles"],
  "acme.reporter": ["/reporting/balances", "/reporting/transactions", "/reporting/reports", "/reporting/builder", "/reporting/saved",
    "/reporting/groups", "/reporting/ask", "/assistant", "/guides", "/guides/treasury-assistant"],
  "acme.files": ["/sft/send", "/sft/received", "/sft/transfers", "/mapping/profiles", "/mapping/profiles/new", "/mapping/lookups"],
  rm1: ["/companies", "/companies/onboard", "/bank-users", "/announcements"],
  bankadmin1: ["/history", "/approvals", "/config", "/config/holidays", "/config/routing", "/mapping/lookups"],
  ops1: ["/ops/audit", "/ops/channel-audit", "/ops/file-loads", "/ops/jobs", "/ops/upload", "/ops/outbound", "/ops/messages", "/ops/transports",
    "/ops/wire-eod", "/ops/unmatched-acks", "/transition"],
  impl1: ["/transition", "/mapping/profiles", "/assistant", "/guides/migration-runbook"],
  "acme.it": ["/settings/devices", "/moving", "/switch", "/payables/files", "/guides/moving-to-treasuryhub"],
  secofficer1: ["/ops/tokens", "/ops/undeliverable", "/bank-users"],
};

for (const [who, pages] of Object.entries(ACCESS)) {
  test(`${who} can open every page their role allows`, async ({ page }) => {
    const errors = watchErrors(page);
    await signIn(page, who);
    for (const path of pages) {
      await page.goto(path);
      await expectPageOk(page, path);
    }
    expect(errors).toEqual([]);
  });
}

// Drill from a list into its detail page by clicking the first row.
const DRILLS: [string, string][] = [
  ["acme.maker", "/payments"],
  ["acme.admin", "/admin/users"],
  ["rm1", "/companies"],
  ["acme.files", "/mapping/profiles"],
];
for (const [who, list] of DRILLS) {
  test(`${who} opens a record from ${list}`, async ({ page }) => {
    const errors = watchErrors(page);
    await signIn(page, who);
    await page.goto(list);
    await expectPageOk(page, list);
    const row = page.locator("tbody tr").first();
    await expect(row).toBeVisible();
    await row.click();
    await expect(page).not.toHaveURL(new RegExp(`${list}$`));
    await expectPageOk(page, `detail from ${list}`);
    expect(errors).toEqual([]);
  });
}

test("the bank side shows the back office header", async ({ page }) => {
  await signIn(page, "ops1");
  await expect(page.getByText("Evergreen Back Office")).toBeVisible();
});

test("a user without access gets a clear message, not a crash", async ({ page }) => {
  await signIn(page, "acme.reporter");
  await page.goto("/admin/users");
  await expect(page.getByText("You do not have access to this page")).toBeVisible();
});
