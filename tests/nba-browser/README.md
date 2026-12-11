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

Hosted TestDriver setup is tracked in [issue #2383](https://github.com/gregoryharper84-ship-it/WOW-Dashboard/issues/2383) and its pilot [PR #2384](https://github.com/gregoryharper84-ship-it/WOW-Dashboard/pull/2384). This workflow uses local Chromium and fixture data.
