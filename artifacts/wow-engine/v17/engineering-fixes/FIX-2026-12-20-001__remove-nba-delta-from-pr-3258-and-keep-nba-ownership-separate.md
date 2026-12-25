# FIX-2026-12-20-001 — Remove NBA delta from PR 3258 and keep NBA ownership separate

- status: FIX_IN_PROGRESS
- linked_postmortem: PM-2026-12-20-001
- implementation_owner: ENGINEERING_AGENT
- risk: R2-restorative
- created_utc: 2026-12-20T18:57:35Z
- updated_utc: 2026-12-20T18:57:35Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Root Cause Being Repaired

NBA fit-regime change in PR #3258 violated the existing default-loader caller contract.

## Acceptance Criteria

- PR #3258 has no delta to `artifacts/wow-engine/v17/basketball_team_event_forward_features.py`.
- The existing NBA default-loader contract test stays unmodified and green on the exact PR head.
- No NBA-only regression test remains in the six-sport test file; NBA work stays in #3200/#3276.

## Allowed Files

- `artifacts/wow-engine/v17/basketball_team_event_forward_features.py` (reverted to `main`; no delta)
- `artifacts/wow-engine/tests/test_v17_six_sport_specialist_restoration_repairs.py` (NBA-only test removed)

## Implementation

Commit `e550b1e429b6fa31f76b8b5dd2a9941235e3f21b` removed the NBA file delta from
PR #3258. Commit `e15c306249999cdd37926ddc2dbff025f52f965c` removed the NBA-only
regression test from the six-sport test file. NBA fit-regime reconciliation stays
with #3200/#3276; no new NBA writer was introduced.

## Regression Test

No new NBA test was added. The pre-existing contract
`tests/test_nba_fit_corpus_window.py::test_forward_feature_and_replay_callers_keep_the_default_loader`
remains unmodified and is the guard. Local focused and wider suites passed after
the change; hosted exact-head checks for the current PR head remain to be observed.

## Independent Review

Pending `INDEPENDENT_REVIEW_AGENT`. Engineering cannot self-approve. System Architect
status is pending because `specialist_ownership` is listed as touched.

## QA

Pending `QA_VERIFICATION_AGENT` after Review PASS.

## Validation Gates

- [x] targeted reproduction red before / green after
- [x] focused six-sport and NCAAB tests locally (75 passed at the repaired code state)
- [x] wider affected suite locally (336 passed at the repaired code state)
- [x] merged-`main` worktree validation (301 passed at the repaired code state)
- [ ] exact-head hosted checks on the final PR head
- [x] `can_execute=false` and dry-run invariants preserved
- [x] `V17_TERMINAL_REDUCER` authority unchanged
- [ ] independent review and System Architect review
- [ ] QA, protected merge, and production verification

## Deployment

Pending `RELEASE_OBSERVABILITY_AGENT` after QA PASS. PR #3258 is still a draft and unmerged.

## Production Verification

Not applicable yet. No production deployment or verification is claimed.

## Rollback

Keep the NBA file at `main`. Do not reapply the removed NBA delta through PR #3258;
future NBA regime work must go through #3200/#3276.
