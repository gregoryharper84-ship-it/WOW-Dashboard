# PM-2026-12-20-002 — NCAAB canonical replay contract unsupported for exact team-box candidate

- status: FIX_IN_PROGRESS
- severity: P1
- domain: NCAAB moneyline replay contract and source policy dispatch
- primary_subsystem: LLP_TEAM_EVENT_ENGINE
- workflow_stage: INDEPENDENT_REVIEW
- current_owner: INDEPENDENT_REVIEW_AGENT
- reported_by: operator
- created_utc: 2026-12-20T18:57:35Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Expected Behavior

The exact NCAAB team-box candidate (`ad334622-dd42-4f8e-a125-3057e2724965`) with
model family `NCAAB_RESULT_FORM_LOGIT_V1` and source policy
`SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1` must route to the canonical
`v17/ncaab_moneyline_replay.py` verifier. Any other source policy must stay
unsupported.

## Actual Behavior

Both the deployed guard and the proposed PR #3258 guard returned
`CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED` for the exact candidate. The canonical
verifier also lacked aware event-clock rejection, source-manifest asset
validation, stored calibrator tamper checks, and receipt persistence.

## Impact

The persisted NCAAB candidate could not complete the certification replay path.
Read-only corpus lineage and artifact/calibrator commitments were not verified
end to end.

## Evidence

- Reported candidate: `ad334622-dd42-4f8e-a125-3057e2724965`.
- Source policy: `SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1`.
- Reported checksum: `c57b95fd02795fc45a8de2240af16d22da4cb93de706a1c90a460b3fe22d1589`.
- Local synthetic reproduction returned `CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED` before the dispatch change.
- Local negative tests reproduced missing calibrator tamper, wrong source-policy, and naive-clock rejection.
- Actual persisted candidate and 5,629-row holdout replay was **NOT** executed because no read-only
  Supabase credentials or database URL are available in this environment.
- Closed PRs #1645 and #1648 are not active writers and were not reopened.

## Reproduction

Run the focused synthetic tests:

- `tests/test_v17_six_sport_specialist_restoration_repairs.py::test_replay_contract_rejects_wrong_source_policy_even_when_family_matches`
- `tests/test_v17_six_sport_specialist_restoration_repairs.py::test_ncaab_replay_contract_routes_only_exact_family_and_source_policy`
- `test_v17_ncaab_moneyline_replay.py::test_tampered_stored_calibrator_detected`
- `test_v17_ncaab_moneyline_replay.py::test_non_ncaab_source_policy_manifest_rejected`
- `test_v17_ncaab_moneyline_replay.py::test_naive_event_clock_is_rejected`

The canonical CLI with no credentials returns the typed block
`NCAAB_REPLAY_READ_CREDENTIAL_UNAVAILABLE`; that is an external-dependency
blocker, not a completed replay.

## Root Cause

`candidate_certification_evidence.py` had no explicit NCAAB family AND
source-policy dispatch to the canonical `ncaab_moneyline_replay` verifier. The
canonical verifier also did not reject naive event times, validate source
manifest policy/license/asset hash/URL, or bind the stored artifact and
calibrator into a persisted receipt.

## Acceptance Criteria

- Only exact family `NCAAB_RESULT_FORM_LOGIT_V1` plus source policy
  `SPORTSDATAVERSE_NCAAB_TEAM_BOX_CC_BY_4_V1` routes to canonical
  `ncaab_moneyline_replay`; wrong policies stay unsupported.
- Canonical verifier rejects naive/missing event times, wrong source policy,
  tampered calibrator or stored artifact, and keeps `can_execute=false` and
  `probability_publishable=false`.
- Positive and negative tests pass on exact PR head; an actual persisted
  candidate replay receipt is required separately before claiming candidate replay.

## Governance Classification

Replay admission and calibrator semantics are protected boundaries. Engineering
does not self-certify or self-approve. `can_execute=false` and
`V17_TERMINAL_REDUCER` remain unchanged.

## Linked Engineering Fixes

- `FIX-2026-12-20-002` — Dispatch exact NCAAB family and source policy to canonical replay verifier.

## Learning Ledger

See the `learning` object for `PM-2026-12-20-002` in `v17/incident-ledger.json`:
failure category `REPLAY_CONTRACT_UNSUPPORTED`, why tests missed it, added
regression tests, architecture lesson, and preventive control.

## Closure Criteria

A new team-governed incident cannot be VERIFIED_CLOSED until root cause, acceptance criteria,
independent review, required System Architect review, QA, release/production verification when
applicable, and Reporter FIXED_VERIFIED closure all pass. Actual persisted replay remains
blocked on read-only database access.
