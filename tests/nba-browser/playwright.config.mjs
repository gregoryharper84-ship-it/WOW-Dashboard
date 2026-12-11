import { defineConfig } from "@playwright/test";

export default defineConfig({
  testMatch: "nba.spec.mjs",
  use: {
    baseURL: "http://127.0.0.1:4173",
    launchOptions: { executablePath: process.env.WOW_CHROMIUM_PATH },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: "node preview.mjs",
    url: "http://127.0.0.1:4173/__wow_nba_fixture",
    reuseExistingServer: false,
  },
});
