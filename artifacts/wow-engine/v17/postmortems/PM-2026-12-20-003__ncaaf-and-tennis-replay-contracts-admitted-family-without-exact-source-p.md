# PM-2026-12-20-003 — NCAAF and tennis replay contracts admitted family without exact source policy

- status: FIX_IN_PROGRESS
- severity: P1
- domain: NCAAF and tennis replay contracts and source policy entitlement
- primary_subsystem: LLP_TEAM_EVENT_ENGINE
- workflow_stage: INDEPENDENT_REVIEW
- current_owner: INDEPENDENT_REVIEW_AGENT
- reported_by: operator
- created_utc: 2026-12-20T18:57:35Z
- runtime_generation: V17_ACTIVE
- terminal_authority: V17_TERMINAL_REDUCER
- can_execute: false

## Expected Behavior

NCAAF and Tennis replay admission must require the exact model family AND the
exact source policy, validate row source manifests and checksums, and enforce
Tennis completed-match/retirement attestation. The NCAAF frozen reconstructed
replay must not be blocked by a live CFBD API credential when every other
source entitlement check remains intact.

## Actual Behavior

The proposed #3258 generic contracts admitted NCAAF and Tennis candidates by
model family alone. Local negative tests showed mismatched source policies were
accepted, row source manifests were not validated for exact policy fields, and
Tennis retirement/completed-match evidence was not enforced. The NCAAF frozen
reconstructed replay also hit the CFBD credential blocker.

## Impact

Broad family-only replay entitlement could admit wrong source-policy candidates.
The actual persisted NCAAF/ATP replay was not executed and the WTA candidate ID
was not identified because no read-only Supabase credentials are available in
this environment.

## Evidence

- NCAAF candidate: `a6d6172f-9129-46ef-8c05-80f3e6026a55`.
- ATP candidate: `e25fa8c1-1972-4b2b-847f-d8653c027c70`; reported `retirement_rows_excluded=true`
  and `COMPLETED_MATCHES_ONLY`.
- WTA candidate: not identified; requires read-only database inspection.
- Local row-manifest test accepted the wrong policy before the fix and rejected it after
  (`SOURCE_MANIFEST_INVALID`).
- Local good-manifest NCAAF and Tennis fixtures cleared `MODEL_SOURCE_CREDENTIAL_MISSING`
  only through the bounded NCAAF frozen-replay exemption.
- Actual persisted candidate replay was **NOT** executed; no replay receipt is claimed.

## Reproduction

Run:

- `tests/test_v17_six_sport_specialist_restoration_repairs.py::test_replay_contract_rejects_wrong_source_policy_even_when_family_matches`
- `tests/test_v17_six_sport_specialist_restoration_repairs.py::test_exact_replay_contract_requires_row_source_policy_match`
- `tests/test_v17_six_sport_specialist_restoration_repairs.py::test_tennis_replay_contract_enforces_retirement_attestation`
- `tests/test_v17_six_sport_specialist_restoration_repairs.py::test_ncaaf_result_form_replay_contract_accepted`

The wrong-policy fixtures produce `CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED` or
`SOURCE_MANIFEST_INVALID`; the good-manifest fixtures do not.

## Root Cause

Generic replay contracts admitted NCAAF and Tennis candidates by model family
alone without an exact source-policy allowlist, row source-manifest bindings, or
completed-match/retirement filtering evidence. The NCAAF frozen reconstructed
replay was also blocked by the live CFBD credential entitlement check even
though all other source entitlement checks still applied.

## Acceptance Criteria

- NCAAF and Tennis replay contracts require exact model family AND exact source
  policy; wrong source policies return `CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED`.
- Row source manifests must match policy, license/URL/asset hash where
  applicable, outcomes, and Tennis completed-match/retirement attestation.
- Only NCAAF frozen reconstructed replay is exempt from the CFBD API credential
  blocker; all other source entitlement checks stay intact.
- Actual persisted candidate replay and WTA identification remain explicit
  external-dependency blockers, not completed evidence.

## Governance Classification

Replay admission and governance-safety checks are protected boundaries.
Engineering does not self-certify or self-approve. NHL source rights remain under
`NHL_SOURCE_RIGHTS_HOLD` and `WOW_NHL_SOURCE_RIGHTS_APPROVED` was not set.

## Linked Engineering Fixes

- `FIX-2026-12-20-003` — Require exact NCAAF and tennis source policies and row manifests.

## Learning Ledger

See the `learning` object for `PM-2026-12-20-003` in `v17/incident-ledger.json`:
failure category `BROAD_REPLAY_ENTITLEMENT`, why tests missed it, added
regression tests, architecture lesson, and preventive control.

## Closure Criteria

A new team-governed incident cannot be VERIFIED_CLOSED until root cause, acceptance criteria,
independent review, required System Architect review, QA, release/production verification when
applicable, and Reporter FIXED_VERIFIED closure all pass. Persisted NCAAF/ATP/WTA replay remains
blocked on read-only database access, and WTA candidate identity remains unverified.
