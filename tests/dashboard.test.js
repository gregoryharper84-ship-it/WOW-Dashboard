import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW Dashboard Smoke", () => {
  it("loads the dashboard and navigates to the Teams section", async (context) => {
    const testdriver = TestDriver(context);
    await testdriver.provision.chrome({ url: "https://ski-angel-suspected-msgstr.trycloudflare.com" });

    const teamsTab = await testdriver.find("Teams navigation tab");
    await teamsTab.click();

    const assertResult = await testdriver.assert("The Teams tab is active and the matchup analysis dashboard is visible");
    expect(assertResult).toBeTruthy();
  });
});
