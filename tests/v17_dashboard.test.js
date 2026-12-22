import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW Command Center Dashboard", () => {
  it("should load the command center and navigate to Daily Scan tab", async (context) => {
    const testdriver = TestDriver(context);

    await testdriver.provision.chrome({ url: "https://ing-undertaken-baseline-situation.trycloudflare.com" });

    const assertDashboard = await testdriver.assert("The WOW Command Center dashboard is visible with the AUTO-PROP ENGINE section and Run Engine button");
    expect(assertDashboard).toBeTruthy();

    const dailyScanTab = await testdriver.find("Daily Scan tab button");
    await dailyScanTab.click();

    const assertDailyScan = await testdriver.assert("The Daily Scan tab is displayed with WOW Daily Scan heading and Session controls");
    expect(assertDailyScan).toBeTruthy();
  });
});
