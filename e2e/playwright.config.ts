// Playwright configuration for the Compose-network E2E suite.
const { defineConfig, devices } = require("@playwright/test");

module.exports = defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  // On CI also write an HTML report and a JUnit file; the workflow uploads both.
  reporter: process.env.CI
    ? [
        ["list"],
        ["html", { open: "never", outputFolder: process.env.PLAYWRIGHT_HTML_REPORT || "playwright-report" }],
        ["junit", { outputFile: process.env.PLAYWRIGHT_JUNIT_OUTPUT_FILE || "results.xml" }],
      ]
    : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL || "http://web",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
