import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

// By default Playwright starts its own server on :8010 with a separate data folder (seeded on first start) and a higher
// login rate limit, because the suite signs in many times a minute. Set E2E_BASE_URL to test an app that is already running.
const external = process.env.E2E_BASE_URL;
const port = 8010;
const backend = path.resolve(process.cwd(), "../backend");
const python = path.join(backend, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");

export default defineConfig({
  testDir: "tests/e2e",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: external || `http://127.0.0.1:${port}`,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: external ? undefined : {
    command: `"${python}" -m uvicorn app.main:app --port ${port}`,
    cwd: backend,
    url: `http://127.0.0.1:${port}/api/health`,
    reuseExistingServer: true,
    timeout: 300_000,
    env: { ENV: "dev", DATA_DIR: path.resolve(process.cwd(), "../data_e2e"), LOGIN_RATE_LIMIT_PER_MINUTE: "1000", RUN_SCHEDULER: "true" },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
