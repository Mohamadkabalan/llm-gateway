import { defineConfig, devices } from "@playwright/test";

// End-to-end against a running stack (`make up`): the UI at SB_ADMIN_UI_URL, signed in
// as "admin" with SWITCHBOARD_ADMIN_PASSWORD. Run with `make test-e2e`.
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.SB_ADMIN_UI_URL ?? "http://127.0.0.1:7081",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
