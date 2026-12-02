import assert from "node:assert/strict";

const { TD_API_KEY, WOW_PREVIEW_SHA, WOW_TESTDRIVER_PREVIEW_URL } = process.env;
assert.ok(TD_API_KEY, "The existing TestDriver credential is required.");
assert.match(WOW_PREVIEW_SHA ?? "", /^[a-f0-9]{40}$/);
const preview = new URL(WOW_TESTDRIVER_PREVIEW_URL);
assert.ok(preview.protocol === "https:" && !preview.username && !preview.password &&
  preview.pathname === "/" && !preview.search && !preview.hash,
  "Set the HTTPS origin of the approved fixture preview.");

const marker = await fetch(new URL("/__wow_nba_fixture", preview), {
  redirect: "error",
  signal: AbortSignal.timeout(10_000),
});
assert.ok(marker.ok, `Fixture marker returned HTTP ${marker.status}.`);
assert.deepEqual(await marker.json(), {
  revision: WOW_PREVIEW_SHA,
  mode: "synthetic-nba-browser",
  can_execute: false,
});
