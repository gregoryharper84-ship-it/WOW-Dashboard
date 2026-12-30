# FIX-2026-12-20-003 — Require exact NCAAF and tennis source policies and row manifests

- status: FIX_IN_PROGRESS
- linked_postmortem: PM-2026-12-20-003
- implementation_owner: ENGINEERING_AGENT
- risk: R2-restorative
- created_utc: 2026-12-20T18:57:35Z
- updated_utc: 2026-12-20T18:57:35Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Root Cause Being Repaired

Family-only replay admission and missing row source-manifest validation.

## Acceptance Criteria

- NCAAF and Tennis replay contracts require exact model family AND exact source
  policy; wrong source policies return `CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED`.
- Row source manifests must match policy, license/URL/asset hash where
  applicable, outcomes, and Tennis completed-match/retirement attestation.
- Only NCAAF frozen reconstructed replay is exempt from the CFBD API credential
  blocker; all other source entitlement checks stay intact.
- Actual persisted candidate replay and WTA identification remain explicit
  external-dependency blockers, not completed evidence.

## Allowed Files

- `artifacts/wow-engine/v17/candidate_certification_evidence.py`
- `artifacts/wow-engine/tests/test_v17_six_sport_specialist_restoration_repairs.py`

## Implementation

Commit `b0c73c025d8c329f2d7fc232eaac9a920fa4577d` tightened NCAAF and Tennis
contracts to exact source policies
`NCAAF_SETTLED_PRIOR_RESULTS_RECONSTRUCTION_V1` and
`VALUEBETTENNIS_CC_BY_4_SETTLED_MAIN_TOUR_SINGLES_V1`, added exact row-manifest
validation and source mapping, and exempted only NCAAF frozen reconstructed
replay from the live CFBD credential blocker. Commit
`e15c306249999cdd37926ddc2dbff025f52f965c` added positive and negative tests.

## Regression Test

- `test_replay_contract_rejects_wrong_source_policy_even_when_family_matches`
- `test_exact_replay_contract_requires_row_source_policy_match`
- `test_tennis_replay_contract_enforces_retirement_attestation`
- `test_ncaaf_result_form_replay_contract_accepted`

Local tests pass at the repaired code state. Actual persisted NCAAF candidate
`a6d6172f-9129-46ef-8c05-80f3e6026a55`, ATP candidate
`e25fa8c1-1972-4b2b-847f-d8653c027c70`, and WTA candidate replay are not
completed; WTA identity and DB corpus were unavailable.

## Independent Review

Pending `INDEPENDENT_REVIEW_AGENT`. Engineering cannot self-approve. System Architect
status is pending because `routing` and `governance_safety` are listed as touched.

## QA

Pending `QA_VERIFICATION_AGENT` after Review PASS.

## Validation Gates

- [x] focused six-sport and NCAAB tests locally
- [x] wider affected suite locally
- [x] merged-`main` worktree validation at the repaired code state
- [ ] exact-head hosted checks on the final PR head
- [ ] actual persisted NCAAF/ATP replay and WTA candidate identification with read-only DB credentials
- [x] NCAAF frozen replay credential exemption is narrow; other entitlement checks remain
- [x] `can_execute=false` and `probability_publishable=false` preserved
- [x] `V17_TERMINAL_REDUCER` authority unchanged
- [ ] independent review and System Architect review
- [ ] QA, protected merge, and production verification

## Deployment

Pending `RELEASE_OBSERVABILITY_AGENT` after QA PASS. PR #3258 is still a draft and unmerged.

## Production Verification

Not applicable yet. No production deployment, real replay receipt, or certification is claimed.

## Rollback

Do not merge the fix if governance rejects it; revert `b0c73c025d8c329f2d7fc232eaac9a920fa4577d`
on the PR branch under the same writer admission. Reverting must not restore broad
family-only replay entitlement.
