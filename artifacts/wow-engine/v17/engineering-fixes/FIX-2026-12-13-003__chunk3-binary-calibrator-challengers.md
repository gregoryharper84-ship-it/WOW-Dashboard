# FIX-2026-12-13-003 — Chunk 3 binary calibrator challenger compare (non-serving)

- **Objective:** `WOW-V17-E2E-RESTORATION-003` / Workstream D
- **Incident:** `#1562`
- **Base package:** PR `#3156` + settlement/duplicate guards `#3159`
- **Governance:** `can_execute=false`, `probability_publishable=false`, `terminal_authority=V17_TERMINAL_REDUCER`

## Problem

NHL legacy Platt on the previously inspected holdout improved Brier/log-loss but regressed ECE. Mission requires comparing Identity, Platt, stronger nested L2 Platt, temperature, beta, rolling-window, and identity fallback — with parameters selected on historical inner validation only, never retuned against the contaminated outer holdout.

## Change

- Added non-serving challengers in `chronological_validator.py`:
  - `fit_identity_calibrator`
  - `fit_temperature_calibrator`
  - `fit_beta_calibrator` (identity-centered 3-parameter beta)
  - `fit_rolling_window_platt_calibrator`
  - `compare_binary_calibrator_challengers_nested` (inner-val selection receipt)
- Wired compare into real NCAAF/NHL holdout audit receipts as `challenger_method_compare_inner_val_only`.
- Promotion remains fail-closed: `fresh_holdout_required_for_promotion=true` / `promotion_blocked_reason=FRESH_HOLDOUT_REQUIRED` when outer holdout was previously evaluated.

## Live diagnostic (previously evaluated corpora — not promotion evidence)

On current on-disk replays, inner-val selection preferred `TEMPERATURE` for NCAAF and NHL home-win and selected-side strata. Outer promotion remains blocked pending fresh untouched chronological holdout evidence.

## Tests

- `artifacts/wow-engine/tests/test_v17_chunk3_calibrator_challengers.py`
- Existing settlement/duplicate guards remain green.

## Non-goals

- No calibrator certification or publication enablement.
- No weakening of ECE/Brier acceptance thresholds.
- No claim that temperature is production-qualified.

## Follow-up — settlement final as-of binding (research review on #3159)

Owner research note: identity+HOME/AWAY settlement guard alone cannot rule out tip-before-split / final-after-fit leakage when splits key on event start.

Added:

- `settlement_final_available_at` / `assert_settlement_final_known_by` / `partition_rows_by_settlement_final_as_of`
- Replay audit binds fit labels to fold as-of (`cutoff`) when authoritative finals exist; otherwise marks `SETTLEMENT_FINAL_TIMESTAMP_MISSING_DIAGNOSTIC_ONLY` and `chronological_acceptance_eligible=false`
- Fixtures: timely final passes; earlier-tip/late-final held as `SETTLEMENT_FINAL_NOT_YET_AVAILABLE`

Still non-serving; no chronological acceptance claimed on current on-disk corpora (no final timestamps).
