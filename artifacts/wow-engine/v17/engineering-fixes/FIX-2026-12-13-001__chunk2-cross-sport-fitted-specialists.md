# FIX-2026-12-13-001 — Chunk 2 Cross-Sport Fitted-Model Specialists & 13-Sport Calibration Audit

- **Objective:** `WOW-V17-E2E-RESTORATION-002` (Coordination: `#1562`, `#2020`)
- **Base SHA:** `620196b79bd180870dbd3d41e92565fa1174bffb`
- **Governance:** `can_execute=false`, `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true`, `terminal_authority=V17_TERMINAL_REDUCER`, `probability_publishable=false` (non-serving research/challenger build; zero ChatGPT PR overlap).

## Reproduced Failure Mechanisms & Permanent Lessons
1. **NBA Scalar Calibration & Missing 3PM Route:** All 7 existing NBA scalar routes (`v17/nba_scalar_fitted_candidate.py`) were hard-blocked on `UNAVAILABLE_CANDIDATE_ONLY`, while `THREE_POINTERS_MADE` was absent across hydration, candidate, settlement, and registry layers. *Lesson:* Model all 9 markets via one physically coherent 7-component joint distribution (`OTHER_PTS + 3*3PM == PTS`) with strictly unpooled `(market, direction)` Platt calibrators and blowout-rest minutes filtering.
2. **NBA Partial-Game Non-Substitution:** Zero dedicated `1Q`/`1H` specialists existed on `main`. *Lesson:* Enforce an explicit `assert_period_isolated()` barrier (`PARTIAL_GAME_FULL_GAME_SUBSTITUTION_FORBIDDEN`) preventing full-game or cross-period probability substitution.
3. **NCAAF/NCAAB/NHL Material-State & Source-Rights Guards:** Real on-disk holdout replays (`ncaaf_holdout_replay_v1.json`, `nhl_holdout_replay_v1.json`) use `IDENTITY_RAW_PROBABILITY_V1`, and commercial-restricted feeds (e.g., MoneyPuck free tier) cannot enter production training. *Lesson:* Bind QB/goalie state into `material_state_digest`, enforce `GOALS <= SHOTS_ON_GOAL` and `GOALS + ASSISTS == POINTS`, and fail closed on unconfirmed starters/lineups or noncommercial data sources.
4. **Registry Publishability Gap Across 13 Sports:** Production registry snapshot (`2026-12-10`) records 31 prop routes across 4 sports with `0` publishable rows and `0` rows in `wow_team_event_specialist_certifications`. Code-only fitting never substitutes for rights-cleared real corpora, non-author SIRT acceptance (`#1563`/`#207`), or independent QA/Release promotion.

## Real On-Disk Chronological Holdout Audits (2,027 Games, 12h Embargo)
- **NCAAF (`ncaaf_holdout_replay_v1.json`, 801 total / 376 holdout):** `IDENTITY_RAW_PROBABILITY_V1` is underconfident on selected sides (`bias=-0.0328`). Chronological Platt (`PLATT_UNPOOLED_NCAAF_SELECTED_SIDE_3ad9221d4572`, `slope=1.2021`) improves Brier (`-0.000758`), Log Loss (`-0.001460`), and ECE (`3.69% -> 1.11%`, `-2.58%`) with positive LB gap (`+0.0574`).
- **NHL (`nhl_holdout_replay_v1.json`, 1,226 total / 602 holdout):** Unconstrained half-season Platt (`PLATT_UNPOOLED_NHL_SELECTED_SIDE_a03e4a2e4124`, `slope=0.5901`) improves Brier (`-0.000414`) and Log Loss (`-0.001327`) but over-damps mean probability and worsens ECE (`1.83% -> 3.52%`, `+1.69%`). Lesson: require stronger slope regularization toward `1.0` or rolling recalibration on NHL before promoting beyond challenger.

## Chunk 3 Calibration Hardening & Nested Chronological L2 Diagnostic
- **Validator Hardening (`chronological_validator.py`):** Added fail-closed guards for out-of-range probabilities (`CALIBRATION_PROBABILITY_OUT_OF_RANGE`), non-binary outcomes (`CALIBRATION_NON_BINARY_OUTCOME`), optimizer non-convergence (`CALIBRATION_OPTIMIZER_FAILED`), empty/push-only holdouts (`metrics_valid=False`, `None` error metrics instead of `0.0`), and `holdout_previously_evaluated=true` / `fresh_holdout_required_for_promotion=true` provenance tags.
- **Nested Unscaled L2 Diagnostic (2,027 actual games, 12h embargo, diagnostic-only):**
  - **NHL (`602` holdout):** Nested unscaled `l2=0.01` (beat Identity on inner-val log loss) raised slope `0.5901 -> 0.8159` and cut ECE degradation by 76.5% (`+1.69% -> +0.40%`, `3.52% -> 2.23%`) while improving Brier (`-0.000323`) and Log Loss (`-0.001080`). Still requires fresh untouched holdout evidence before promotion.
  - **NCAAF (`376` holdout):** Nested unscaled `l2=0.5` (`slope=1.0264`, did not beat Identity on inner-val log loss) still improved outer Brier (`-0.000417`), Log Loss (`-0.000941`), and ECE (`3.69% -> 2.95%`, `-0.75%`).
