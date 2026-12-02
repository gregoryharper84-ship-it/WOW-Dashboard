import { defineConfig } from "vitest/config";
import TestDriver from "testdriverai/vitest";

export default defineConfig({
  test: {
    include: ["nba.replay.test.mjs"],
    setupFiles: ["testdriverai/vitest/setup"],
    reporters: ["default", TestDriver()],
    retry: 0,
    testTimeout: 300_000,
    hookTimeout: 60_000,
  },
});
