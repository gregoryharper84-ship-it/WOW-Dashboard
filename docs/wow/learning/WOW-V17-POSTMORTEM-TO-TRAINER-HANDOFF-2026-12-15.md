# WOW V17 postmortem-to-trainer handoff

Date: 2026-12-15
Tracking: #2164
Scope: additive, advisory-only integration

## What changed

The existing continuous-intelligence coordinator captures settled PROP/EVENT observations, forms Core Intelligence cohorts, produces challenger proposals, and persists those proposals in the append-only wow_intelligence_challenger_proposals ledger. The universal in-house trainer and candidate-only refit scheduler already exist.

This change connects those systems without creating a new trainer, model, worker, schedule, or approval authority:

1. Each generated challenger proposal receives a deterministic trainer_handoff object inside its existing JSON recipe.
2. The handoff compiler maps exact Core Intelligence cohort identities to an existing trainer route, the existing refit scheduler, or the existing model-improvement experiment workflow.
3. Unsupported, underspecified, low-sample, fixture-only, or unsafe proposals receive typed HOLDs.
4. The continuous-intelligence cycle exposes routed/held handoff counts in its existing fourth-stage receipt.
5. A dedicated append-only trainer-handoff ledger persists receipts independently of the immutable proposal table. This makes handoffs durable even when the source proposal was recorded before this integration.

## Routing rules

- Event specialist proposals can route to an existing team-event trainer. Event recalibration/feature proposals remain held until role-aware event cohort evidence is available.
- Prop training/refit requires a direction-specific cohort. A pooled specialist scorecard cannot mix MORE and LESS.
- Recalibration proposals route to the existing refit_scheduler, not a duplicate trainer.
- Signal ablation and market-timing proposals route to the existing experiment-only workflow.
- Fixture-only adapters, unsupported sports/stat families, and inventory-only adapters remain typed HOLDs.
- A routed item is a handoff only. It does not mean training ran or a candidate exists.

## Required evidence before any actual fit

- Immutable pregame forecast and feature snapshots.
- Exact sport, league, event, market, stat, direction, model and calibrator identity.
- Independent official settlement receipts and mature labels.
- Source-rights evidence for the intended research/training use.
- Exact dataset digest and training-code SHA.
- Event-grouped chronological train/calibration/holdout splits.
- Paired champion/challenger Brier and log-loss, calibration and lower-bound reliability.
- Counterexamples and adjacent-lane nonregression evidence.

## Verification

From artifacts/wow-engine:

    python -m pytest -q test_v17_postmortem_training_bridge.py test_v17_continuous_intelligence_cycle.py
    python -m pytest -q tests/test_v17_d1_promotion_review_evidence.py

## Non-goals and invariants

- No automatic model fitting from narrative postmortems.
- No source prediction or settlement mutation.
- No candidate certification, promotion, publication or production probability change.
- No wager execution.
- No new source collection, credentials, spend, worker, schedule or release controller. The one new table is a read/append-only research ledger.
- can_execute=false; V17_TERMINAL_REDUCER remains the sole terminal authority.

The umbrella issue #2164 remains open until genuine source-rights, frozen-data, actual fit, replay, independent review and any required production acceptance are separately evidenced.
