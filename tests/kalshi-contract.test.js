import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW Engine Health & Kalshi Isolation", () => {
  it("should verify engine health and can_execute=false", async (context) => {
    const testdriver = TestDriver(context);

    await testdriver.provision.chrome({ url: "https://wow-governed-probability-engine.onrender.com/health/ready" });

    const assertResult = await testdriver.assert("The screen displays the JSON response with can_execute false and status ok");
    expect(assertResult).toBeTruthy();
  });
});
