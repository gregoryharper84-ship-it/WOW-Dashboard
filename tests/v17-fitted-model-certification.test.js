import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW V17 Command Center and Model Governance", () => {
  it("should load the command center, switch to Prop Pool, and expand Gate Regression QA", async (context) => {
    const testdriver = TestDriver(context);

    await testdriver.provision.chrome({ url: "https://reproduced-transcription-female-habits.trycloudflare.com" });

    const reloadButton = await testdriver.find("Reload button", { timeout: 10000 });
    if (reloadButton) {
      await reloadButton.click();
    }

    const assertLoaded = await testdriver.assert("the WOW Command Center page is loaded with LIVE indicator and Run Engine button");
    expect(assertLoaded).toBeTruthy();

    const propPoolTab = await testdriver.find("Prop Pool tab");
    await propPoolTab.click();

    const assertPropPool = await testdriver.assert("the Live Prop Pool section with filter options and status feed is visible");
    expect(assertPropPool).toBeTruthy();

    const poolText = await testdriver.find("Live Prop Pool text");
    await poolText.click();
    await testdriver.pressKeys(["PageDown"]);

    const qaPanel = await testdriver.find("Gate Regression QA panel");
    await qaPanel.click();

    const assertQA = await testdriver.assert("Running gate regression tests is visible in the Gate Regression QA panel");
    expect(assertQA).toBeTruthy();
  });
});
