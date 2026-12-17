import { test, expect } from "@playwright/test";

test("Teams renders NBA moneyline and filters out other sports and market types", async ({ page, request }) => {
  const marker = await request.get("/__wow_nba_fixture");
  expect(await marker.json()).toEqual({
    revision: process.env.WOW_PREVIEW_SHA,
    mode: "synthetic-nba-browser",
    can_execute: false,
  });

  await page.goto("/");
  await expect(page.getByText("Auto-Prop Engine", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: /Teams$/ }).first().click();
  const board = page.locator("#tab-team");
  const nba = board.getByRole("button", { name: /NBA$/ }).filter({ hasNotText: "WNBA" });
  await nba.click();
  await expect(nba).toHaveClass(/active/);
  await board.locator("#llp_bettype").selectOption("moneyline");
  const card = board.locator(".lm-game-card");
  await expect(card).toHaveCount(1);
  await expect(card).toContainText("Boston Celtics");
  await expect(card).toContainText("New York Knicks");
  await expect(card).toContainText("-135");
  await expect(card).toContainText("QUALIFIED");
  await expect(card).not.toContainText("Toronto Maple Leafs");
  await expect(card).not.toContainText("Boston Fixture Spread");
});

for (const hold of [false, true]) {
  test(hold ? "NBA prop HOLD shows the lineup blocker and withholds probability" : "NBA prop shows its publishable dry-run receipt", async ({ page }) => {
    await page.goto("/final-lock/");
    await expect(page.getByText(/can_execute=false/)).toBeVisible();
    await page.getByLabel("Player", { exact: true }).fill("Fixture Guard");
    await page.getByLabel("Stat type").fill("POINTS");
    await page.getByLabel("Event ID").fill(hold ? "fixture-hold" : "fixture-ready");
    await page.getByLabel("Event start (ISO with timezone)").fill("2026-12-08T01:00:00Z");
    await page.getByLabel("Exact line").fill("24.5");
    await page.getByRole("button", { name: "Submit governed request" }).click();

    const receipt = page.getByRole("region", { name: "V17 backend receipt" });
    await expect(receipt).toContainText(hold ? "HOLD" : "MODEL_QUALIFIED");
    await expect(receipt).toContainText(`Publishable: ${!hold}`);
    await expect(receipt).toContainText(`Rank eligible: ${!hold}`);
    if (hold) {
      await expect(receipt).toContainText("NBA_LINEUP_EVIDENCE_MISSING");
      await expect(receipt.getByText(/Calibrated probability:/)).toHaveCount(0);
      await expect(receipt.getByText(/Prediction ID:/)).toHaveCount(0);
    } else {
      await expect(receipt).toContainText("Calibrated probability: 0.61");
      await expect(receipt).toContainText("nba-ui-fixture-prediction");
    }
  });
}
