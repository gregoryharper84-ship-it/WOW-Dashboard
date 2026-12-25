# FIX-2026-12-20-002 — Dispatch exact NCAAB family and source policy to canonical replay verifier

- status: FIX_IN_PROGRESS
- linked_postmortem: PM-2026-12-20-002
- implementation_owner: ENGINEERING_AGENT
- risk: R2-restorative
- created_utc: 2026-12-20T18:57:35Z
- updated_utc: 2026-12-20T18:57:35Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Root Cause Being Repaired

Missing exact NCAAB replay dispatch and incomplete canonical verifier provenance/
calibrator/clock checks.

## Acceptance Criteria

- Only exact family `NCAAB_RESULT_FORM_LOGIT_V1` plus source policy
  `SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1` routes to canonical
  `ncaab_moneyline_replay`; wrong policies stay unsupported.
- Canonical verifier rejects naive/missing event times, wrong source policy,
  tampered calibrator or stored artifact, and keeps `can_execute=false` and
  `probability_publishable=false`.
- Positive and negative tests pass on exact PR head; an actual persisted
  candidate replay receipt is required separately before claiming candidate replay.

## Allowed Files

- `artifacts/wow-engine/v17/candidate_certification_evidence.py`
- `artifacts/wow-engine/v17/ncaab_moneyline_replay.py`
- `artifacts/wow-engine/tests/test_v17_six_sport_specialist_restoration_repairs.py`
- `artifacts/wow-engine/test_v17_ncaab_moneyline_replay.py`

## Implementation

- `b0c73c025d8c329f2d7fc232eaac9a920fa4577d` added exact NCAAB family and source-policy constants
  and dispatched only that exact pair to the canonical verifier.
- `feb5f6ad0fd76f1efb7505d483ae0ab088283b98` strengthened the canonical verifier: aware event-time
  rejection, source manifest policy/license/asset hash/URL checks, stored artifact and calibrator
  checks, canonical DB adapter, receipt persistence, and `verifier_code_revision`.
- `e15c306249999cdd37926ddc2dbff025f52f965c` and
  `f2ff65c104109e31157187aaad67dd7ecc2c9bc6` added exact route, wrong-policy, manifest,
  tampered-calibrator, naive-clock, and canonical adapter tests.

## Regression Test

Local synthetic positives and negatives pass at the repaired code state:

- `test_ncaab_replay_contract_routes_only_exact_family_and_source_policy`
- `test_replay_contract_rejects_wrong_source_policy_even_when_family_matches`
- `test_tampered_stored_calibrator_detected`
- `test_non_ncaab_source_policy_manifest_rejected`
- `test_naive_event_clock_is_rejected`
- `test_canonical_certification_adapter_reproduces_and_persists`

Actual persisted candidate replay for `ad334622-dd42-4f8e-a125-3057e2724965`
was not run; no real DB receipt exists in this environment.

## Independent Review

Pending `INDEPENDENT_REVIEW_AGENT`. Engineering cannot self-approve. System Architect
status is pending because `routing` and `calibration_semantics` are listed as touched.

## QA

Pending `QA_VERIFICATION_AGENT` after Review PASS.

## Validation Gates

- [x] focused six-sport and NCAAB tests locally
- [x] wider affected suite locally
- [x] merged-`main` worktree validation at the repaired code state
- [ ] exact-head hosted checks on the final PR head
- [ ] actual persisted NCAAB candidate/corpus replay with read-only DB credentials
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
and `feb5f6ad0fd76f1efb7505d483ae0ab088283b98` on the PR branch under the same writer admission.
Reverting must not be used to weaken source-policy checks.
