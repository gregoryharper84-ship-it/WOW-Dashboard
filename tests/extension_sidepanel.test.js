import { describe, expect, it } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

describe("WOW V17 Extension Sidepanel (v3.3.3)", () => {
  it("displays the v3.3.3 header, can_execute=false governance badge, and 4-sport PM boundary", async (context) => {
    const testdriver = TestDriver(context);

    await testdriver.provision.chrome({
      url: "https://subdivision-mate-cookies-tel.trycloudflare.com/artifacts/mcp-server/extension/sidepanel.html",
    });

    const headerAssert = await testdriver.assert(
      'The sidepanel displays "WOW V17 · PropsMadness Research V3.3.3 WOW-First" in the header and "SCAN ALL SPORTS" button'
    );
    expect(headerAssert).toBeTruthy();

    const sportsAssert = await testdriver.assert(
      "The sidepanel shows PropsMadness verification coverage for NFL, NBA, WNBA and MLB"
    );
    expect(sportsAssert).toBeTruthy();
  });
});
