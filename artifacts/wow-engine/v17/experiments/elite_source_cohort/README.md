# Elite source cohort — Step 1 pick ledger

Research-only, offline implementation of the immutable pick/slip record and deterministic grading contract for WOW issue #2922.

## Scope

- Stores one slip row plus one row per leg, including the price/probability fields needed for later WOW-versus-ELITE-versus-Kalshi comparison; raw source content stays out of the ledger.
- Labels historical `WINNERS_ONLY` records so they are retained for audit but excluded from hit-rate/training cohorts.
- Requires an explicit rights-attestation reference for ELITE-source capture.
- Preserves capture time and event start; a capture at or after start is classified LIVE, never pregame.
- Stores one slip and its exact leg set. Exact replay is idempotent; changed or partial replays are rejected.
- Adds an append-only `submission_proofs` table. Only an ELITE, pregame, non-`WINNERS_ONLY` slip with a proof hash matching the original receipt hash, proof reference and verifier attestation can be classified `ACTUAL_SUBMITTED`. Public winners-only receipts and unverified posts/recaps have distinct classes; unclassified slips are never silently promoted. PropsMadness candidates and retrospective selections remain separate datasets.
- Uses SQLite append-only tables with UPDATE/DELETE triggers for slips, legs, grade events and submission proofs.
- Grades only exact event/player/stat identities supplied by an upstream verified official-outcome receipt. MORE/LESS, PUSH, VOID and unresolved states are distinct.
- Corrected official outcomes append a new grade event linked to the prior grade; historical grade rows are not overwritten.
- Submission-proof classifications are immutable and idempotent. Cohort counts keep ACTUAL_SUBMITTED separate from winner-only, unverified and unclassified records.
- Does not infer platform-specific combo settlement when a leg pushes or voids.

## Explicit boundaries

This is an offline research contract, not a production persistence service, source-capture integration, official-stat fetcher, authentication mechanism, WOW V17 fitted scorer, calibration lane, ranking authority, or wager interface. The caller must supply a verified official outcome receipt; this module validates its identity and immutable reference shape but does not authenticate the issuing authority. Existing V17 fitted predictions and official outcomes remain in their canonical V17 lanes. No production database, Render setting, workflow, model artifact, fitted probability, threshold, terminal reducer, or execution permission is changed. `can_execute=false`.

## Validation

Run:

```bash
python -m pytest -q artifacts/wow-engine/tests/test_elite_pick_ledger.py
```

The tests use synthetic fixtures only. They do not claim that historical Elite/Discord slips have been rights-cleared, loaded, or independently settled.

## Remaining Step 1 acceptance

- Obtain and document the rights-approved minimized historical source dataset outside GitHub.
- Bind each ACTUAL_SUBMITTED slip to the original pregame platform position receipt and append its proof classification.
- Load all eligible consecutive source slips, including losses, pushes, voids, missing and unresolved records; deduplicate exact slips/legs without hiding coverage gaps.
- Bind official result receipts to each exact event/player/stat/line/side/settlement and independently reconcile the grade output.
- Demonstrate deterministic full-cohort regrade and independent acceptance on the exact PR head.

Until those conditions pass, Step 1 remains `WORKING_NOT_COMPLETE`.
