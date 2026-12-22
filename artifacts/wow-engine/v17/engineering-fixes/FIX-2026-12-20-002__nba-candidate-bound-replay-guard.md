# FIX-2026-12-20-002 — NBA candidate-bound replay execution-guard contract

- **Incident:** #1950
- **Risk:** R1 — candidate replay was incorrectly held; no unsafe execution was enabled.
- **State:** PATCH_PREPARED_FOR_INDEPENDENT_REVIEW
- **Affected paths:**
  - `artifacts/wow-engine/basketball_training_replay.py`
  - `artifacts/wow-engine/test_v17_basketball_training_replay_candidate_binding.py`

## Root cause

The candidate binding producer returns the safety flag `can_execute: false` on the top-level binding receipt. Its nested `candidate` object intentionally contains only immutable artifact, calibrator, feature-schema, dataset, code and ordered-corpus identity fields. The consumer incorrectly read `can_execute` from the nested candidate, so an absent field was treated as a safety violation and candidate-scoped replay was always held.

## Correction

Validate the explicit `can_execute: false` on the producer receipt before invoking replay. Do not add execution flags to the immutable candidate identity object. Missing or true receipt-level flags remain typed holds. The replay continues to receive the exact candidate identity and never falls back to the incumbent registry.

## Regression coverage

- Positive path: candidate identity omits `can_execute`; explicit receipt-level false permits candidate-scoped replay.
- Negative paths: missing or true receipt-level guard blocks replay.
- Existing tests continue to cover incomplete binding, identity mismatch, no incumbent registry read, and WNBA non-applicability.
- Every output remains `can_execute: false`; no promotion or publication is attempted.

## Architecture lesson

Keep safety/authorization metadata on the operation receipt and immutable model identity on the candidate object. Consumers must validate the guard at the same contract layer where producers emit it. Tests must use the real producer object shape rather than duplicating receipt fields into fixtures.

## Release boundary

No production database writes, candidate fit, certification promotion, live scoring, trading, or deployment is part of this patch. Hosted exact-head CI and independent QA/Release review are required before merge.
