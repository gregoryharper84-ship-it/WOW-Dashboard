import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW Command Center Dashboard", () => {
  it("loads dashboard, selects NBA sport filter, and navigates tabs", async (context) => {
    const testdriver = TestDriver(context);

    await testdriver.provision.chrome({ url: "https://powell-hamburg-latinas-samuel.trycloudflare.com" });

    const dashboardVisible = await testdriver.assert(
      "The WOW Command Center dashboard is visible with navigation tabs and Auto-Prop Engine"
    );
    expect(dashboardVisible).toBeTruthy();

    const nbaButton = await testdriver.find("NBA filter button in the Sports selector");
    await nbaButton.click();

    const nbaSelected = await testdriver.assert("The NBA sports filter is actively selected");
    expect(nbaSelected).toBeTruthy();

    const teamsTab = await testdriver.find("Teams tab in top navigation bar");
    await teamsTab.click();

    const teamsVisible = await testdriver.assert(
      "The Teams tab is highlighted and the dashboard board view is displayed"
    );
    expect(teamsVisible).toBeTruthy();
  });
});
