import { expect, test } from "vitest";
import { TestDriver } from "testdriverai/vitest/hooks";

test("replay the synthetic NBA moneyline and player-prop HOLD in TestDriver", async (context) => {
  const driver = TestDriver(context, { newSandbox: true });
  await driver.provision.chrome({ url: process.env.WOW_TESTDRIVER_PREVIEW_URL });
  await driver.find("Teams tab in the top navigation bar").click();
  await driver.find("NBA button within the Teams board sports filters, between MLB and NHL").click();
  await driver.find("All Types dropdown within the Teams board controls").click();
  await driver.find("Moneyline option in the open market type dropdown").click();
  expect(await driver.assert("The NBA filter is selected and the Teams board displays Boston Celtics versus New York Knicks, with a -135 moneyline")).toBeTruthy();

  await driver.find("Open synthetic V17 prop fixture link above the Teams board").click();
  for (const [label, value] of [
    ["Player", "Fixture Guard"],
    ["Stat type", "POINTS"],
    ["Event ID", "fixture-hold"],
    ["Event start (ISO with timezone)", "2026-12-08T01:00:00Z"],
    ["Exact line", "24.5"],
  ]) {
    await driver.find(`The input labeled "${label}" on the Score one exact prop form`).click();
    await driver.type(value);
  }
  await driver.find("Submit governed request button").click();
  expect(await driver.assert("The V17 backend response visibly shows HOLD, NBA_LINEUP_EVIDENCE_MISSING, Publishable false, and Rank eligible false")).toBeTruthy();
});
