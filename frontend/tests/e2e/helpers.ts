import { expect, type Page } from "@playwright/test";

export const PASSWORD = "Password1!";

/** Sign in through the real login screen; the MFA code comes from the dev-only TOTP endpoint. */
export async function signIn(page: Page, loginId: string) {
  await page.goto("/login");
  await page.getByLabel("User ID").fill(loginId);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Continue" }).click();
  const code = await page.request.get(`/api/dev/totp/${loginId}`).then((r) => r.json());
  await page.getByLabel("Code").fill(code.code);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page).not.toHaveURL(/\/login/);
}

/** Collect uncaught page errors and failed API calls (5xx) while a test runs. */
export function watchErrors(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  // Console errors include render crashes caught by the error boundary and Content-Security-Policy violations.
  // Failed requests are reported through the response check below instead (4xx is expected for some validation paths).
  page.on("console", (m) => {
    if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(`console: ${m.text().slice(0, 300)}`);
  });
  page.on("response", (r) => {
    if (r.url().includes("/api/") && r.status() >= 500) errors.push(`${r.status()} ${r.request().method()} ${r.url()}`);
  });
  return errors;
}

export async function expectPageOk(page: Page, path: string) {
  await expect(page.getByRole("heading", { level: 1 }), path).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(page.getByText("You do not have access to this page"), path).toHaveCount(0);
  await expect(page.getByText("This could not be loaded."), path).toHaveCount(0);
  await expect(page.getByText("This page could not be shown"), path).toHaveCount(0);
  await expect(page.getByText("Page not found"), path).toHaveCount(0);
}

