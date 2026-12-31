# FIX-2026-12-31-001 — Block cross-sport ncaa.com path matches in GDELT GKG sport filter

- status: FIX_IN_PROGRESS
- linked_postmortem: PM-2026-12-31-001
- implementation_owner: ENGINEERING_AGENT
- risk: R1
- created_utc: 2026-12-31T18:45:50Z
- updated_utc: 2026-12-31T18:45:50Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Root Cause Being Repaired

`_row_matches_sport` applied soccer's generic `/football` `SPORT_PATH_RE`
marker to `ncaa.com` paths owned by `americanfootball_ncaaf`. An NCAA football
article URL was therefore accepted for soccer.

## Acceptance Criteria

- NCAA football paths on ncaa.com and data.ncaa.com are rejected for soccer while still accepted for americanfootball_ncaaf.
- Generic /football paths on other hosts still match soccer.
- Existing NCAAF/NCAAB and neighboring news adapter tests still pass.

## Allowed Files

artifacts/wow-engine/v17/gdelt_gkg_fallback.py; artifacts/wow-engine/test_v17_gdelt_gkg_fallback.py

## Implementation

PR #3437 (branch `fix/2749-gdelt-soccer-ncaa-football-path`, exact head
`2688e1019ea9981ac25222d960212f207f39bb05`, base main
`0843d19972466e2567b16b9bace68f7b9b8f54ac`).

In `_row_matches_sport`, before the generic `SPORT_PATH_RE` fallback, a
host+path prefix owned by another sport in `SPORT_HOST_PATH_PREFIXES` now
blocks the match. Title rules, matching for the owning sport, HTTPS, timestamp,
attribution and request limits are unchanged.

## Regression Test

- `test_ncaa_com_paths_do_not_match_soccer`: rejects `ncaa.com`/`data.ncaa.com`
  football and basketball-men paths for soccer.
- `test_soccer_generic_football_path_still_matches`: generic `/football` on
  another host still matches soccer.
- Focused suites: `test_v17_gdelt_gkg_fallback.py`,
  `test_v17_news_feed_research_adapter.py`, `test_v17_news_active_slate.py`
  → 105 passed.

## Independent Review

Pending INDEPENDENT_REVIEW_AGENT. Engineering cannot self-approve. PR #3437 is
open and has not passed required exact-head checks.

## QA

Pending QA_VERIFICATION_AGENT after Review PASS.

## Validation Gates

- targeted reproduction
- relevant unit/integration tests
- neighboring failure-path/contract tests
- full applicable WOW regressions
- OpenAPI/schema validation when applicable
- can_execute=false and dry-run invariants
- V17_TERMINAL_REDUCER authority
- diff-boundary verification
- required GitHub checks

## Deployment

Pending RELEASE_OBSERVABILITY_AGENT after QA PASS. PR #3437 is not merged or
deployed.

## Production Verification

Pending. Do not mark VERIFIED_CLOSED until fresh applicable production evidence
confirms the original defect is absent and no new P0/P1 issue appears.

## Rollback

Revert PR #3437 commit `2688e1019ea9981ac25222d960212f207f39bb05` if merged.
