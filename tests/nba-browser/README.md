# NBA browser smoke tests

The GitHub workflow builds Final Lock from the pull request's exact commit and serves it alongside the Command Center Teams board on loopback. Fixtures exercise NBA moneyline filtering, a publishable player-prop receipt, and a lineup-evidence HOLD with disabled execution. The fixture server does not use provider keys, Render, Supabase or production data. The suite checks presentation and request wiring. Actual scoring, certification and publication still require backend evidence and the normal release checks.

To run the fixture suite from the repository root:

```sh
npm exec --yes --package=pnpm@10.17.1 -- pnpm --filter @workspace/final-lock... install --frozen-lockfile
npm exec --yes --package=pnpm@10.17.1 -- pnpm --filter @workspace/final-lock build
npm --prefix tests/nba-browser ci --ignore-scripts
(cd tests/nba-browser && npx playwright install chromium)
WOW_PREVIEW_SHA="$(git rev-parse HEAD)" npm --prefix tests/nba-browser test
```

## TestDriver replay

For hosted replay, use an approved, temporary HTTPS preview that forwards to `preview.mjs` built from the same commit. Serve only the synthetic fixture. The hosted test checks the preview marker and revision before it starts the sandbox. Set the GitHub variable `WOW_TESTDRIVER_PREVIEW_URL` and supply the existing TestDriver credential through the `TD_API_KEY` secret.

When the vendor account is verified to permit a run without incremental cost, set `WOW_TESTDRIVER_ZERO_COST_VERIFIED` to `true` and manually dispatch **WOW NBA browser smoke** with **testdriver_replay** enabled. The hosted job uses a single sandbox with no test retries. Clear the verification variable when the account condition stops applying. Browser fixture CI runs on relevant PRs independently of hosted replay.
