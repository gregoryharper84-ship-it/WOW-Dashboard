# PM-2026-12-20-001 — PR 3258 NBA forward-feature default-loader regression

- status: FIX_IN_PROGRESS
- severity: P1
- domain: NBA forward-feature default-loader contract in six-sport integration PR
- primary_subsystem: LLP_TEAM_EVENT_ENGINE
- workflow_stage: INDEPENDENT_REVIEW
- review_status: PENDING
- current_owner: INDEPENDENT_REVIEW_AGENT
- reported_by: operator
- created_utc: 2026-12-20T18:57:35Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Expected Behavior

PR #3258 is a six-sport integration repair. It must not modify the NBA-owned
`v17/basketball_team_event_forward_features.py` file, and existing NBA default-loader
caller contracts must remain green.

## Actual Behavior

Original PR head `20b9f1446c1641e8977784f2d0038dd02d4f03c8` failed the existing default-loader
caller contract in hosted `wow-engine-verify` after the PR added an NBA fit-regime path.

## Impact

Hosted exact-head CI was red on PR #3258. The NBA change crossed ownership boundaries
tracked by #3200 and #3276.

## Evidence

- Hosted failure on `20b9f1446c1641e8977784f2d0038dd02d4f03c8` in the NBA fit-corpus window test file.
- Local reproduction was RED before reverting the NBA file to `main` and GREEN after.
- Commits `e550b1e429b6fa31f76b8b5dd2a9941235e3f21b` and `e15c306249999cdd37926ddc2dbff025f52f965c`
  removed the NBA file delta and the NBA-only test from PR #3258.

## Reproduction

Run the existing NBA default-loader caller contract test at PR head
`20b9f1446c1641e8977784f2d0038dd02d4f03c8`; it fails before restoring the NBA forward-feature
file to `main` and passes after.

## Root Cause

PR #3258 changed `basketball_team_event_forward_features.py` to add an NBA fit-regime path,
violating the pre-existing default-loader caller contract. The NBA-only test passed in
isolation but did not exercise the existing caller contract run by hosted CI.

## Acceptance Criteria

- PR #3258 has no delta to `v17/basketball_team_event_forward_features.py`.
- The existing NBA default-loader contract test stays unmodified and green on the exact PR head.
- No NBA-only regression test remains in the six-sport test file; NBA work stays in #3200/#3276.

## Governance Classification

Preserve exact V17 typed failure semantics and `V17_TERMINAL_REDUCER` authority. NBA ownership
remains separate under #3200/#3276; this repair does not introduce another NBA writer.

## Linked Engineering Fixes

- `FIX-2026-12-20-001` — Remove NBA delta from PR 3258 and keep NBA ownership separate.

## Learning Ledger

See the `learning` object for `PM-2026-12-20-001` in `v17/incident-ledger.json`:
failure category `CI_CONTRACT_REGRESSION`, reproduction, retained regression test,
architecture lesson, and preventive control.

## Closure Criteria

VERIFIED_CLOSED requires independent review, required System Architect review, QA,
release/production verification when applicable, and Reporter FIXED_VERIFIED closure.
None of those independent approvals are claimed by engineering here.
