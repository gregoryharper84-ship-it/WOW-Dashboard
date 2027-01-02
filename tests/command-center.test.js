import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW Command Center and Extension Health", () => {
  it("should load the command center dashboard and display active monitoring state", async (context) => {
    const testdriver = TestDriver(context);

    await testdriver.provision.chrome({ url: "https://lake-challenge-sticks-pdf.trycloudflare.com" });

    const assertHeader = await testdriver.assert("The WOW Command Center logo and header are visible");
    expect(assertHeader).toBeTruthy();

    const slipsNav = await testdriver.find("Slips navigation button in the top navigation bar");
    await slipsNav.click();

    const assertSlips = await testdriver.assert("The Slip Builder heading and controls are displayed");
    expect(assertSlips).toBeTruthy();
  });
});
