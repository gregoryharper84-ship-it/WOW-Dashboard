# Elite-Plus NBA Player DNA Registry Contract

Status: implementation contract / research-only
Parent: WOW-Dashboard issue #2922
Design source: approved Elite-Plus selector design (2026-12-21)

## Purpose

Maintain a bounded, refreshable NBA player research universe (initial target: 60 players) and learn each player's strongest statistical markets without treating reputation, historical hit rates, or Elite's selections as probability authority.

This is a registry and evidence contract, not a new model, controller, publication path, or execution capability.

## Scope

1. Seed an initial target universe of approximately 60 active NBA players, with overlapping role tags:
   - primary scorer
   - lead playmaker
   - primary rebounder
   - high-usage all-around
2. Keep roster membership dynamic. Players outside the seed universe may enter when role/opportunity evidence warrants; inactive, traded, injured, or role-changed players are re-evaluated rather than silently retained.
3. Store player-market fingerprints independently for points, rebounds, assists, threes, and PRA (plus supported specialist markets as available).
4. Evaluate MORE and LESS at each exact listed threshold. Do not infer a PrizePicks line from PropsMadness, a sportsbook, or another platform.
5. Preserve pregame as-of timestamps and source provenance for every feature and market snapshot.
6. Feed qualified candidates into the existing Elite-Plus selector only. Do not create a parallel engine or controller.

## Minimum data contract

Each player record:
- stable player ID (provider IDs plus canonical crosswalk)
- canonical name, current team, position, active roster status
- role tags (many-to-many; no exclusive role)
- eligibility state and explicit eligibility reasons
- last verified roster timestamp and source receipt

Each player-market snapshot:
- player ID, event ID, sport/league, market/stat type
- exact platform, line, direction, period, price/payout and capture timestamp
- L3/L5/L10/L15/L30/season game-level observations where available
- average, median, variance/dispersion, hit counts, pushes, voids, sample size
- minutes/opportunity per game and teammate-availability context
- opponent/matchup context with source and as-of timestamp
- model version, input snapshot ID, missing-data reasons
- outcome and official settlement reference after the event

Every value must distinguish unknown, unavailable, stale, and observed zero. Never impute missing role, minutes, injury, market, or outcome evidence as zero.

## Player-market fingerprint

A fingerprint is conditional, not a permanent label. It summarizes the player's historical distribution for a market under comparable role, minutes, lineup, and opponent conditions. It must:
- compare all supported markets for the player;
- compare all exact available thresholds and both directions;
- quantify uncertainty and sample size;
- include role/minutes sensitivity and explicit failure paths;
- avoid L10-first ranking and avoid treating hit rate as next-event probability;
- remain research-only unless the controlling fitted specialist and V17 terminal governance independently authorize publication.

## Candidate and card rules

- Registry size target is approximately 60, not a hard whitelist.
- The daily screening count is an operational workload estimate, not a guaranteed candidate count.
- The selector may return zero, one, or two plays. Never force two.
- Each leg must satisfy the existing Elite-Plus calibrated lower-bound requirement (at least 65%) and exact-price qualification.
- A two-leg combination must pass the existing joint-probability / correlation guard; the joint lower bound must exceed the all-in break-even probability by at least four percentage points.
- The same shared simulation must represent minutes, usage/opportunities, game script, teammate availability, and common failure paths.
- If exact market, pregame timestamp, required inputs, price, or valid settlement evidence is missing, fail closed for the affected qualification.

## Validation requirements

1. Roster crosswalk: duplicate IDs, traded players, two-way/inactive status, missing team and ambiguous identity.
2. Role tags: overlapping roles, role changes, no reputation-based auto-eligibility.
3. Temporal integrity: post-tip data cannot enter pregame features; stale and future timestamps reject.
4. Market integrity: exact platform/line/side/period; PP and PM thresholds never merge.
5. Distribution integrity: pushes/voids, small samples, missing games, and monotonic threshold probabilities.
6. Fingerprint integrity: minutes/role splits, teammate availability splits, sample uncertainty and failure scenarios.
7. Selection: zero-play day, one-play day, two-play cap, no forced second leg.
8. Combination: joint probability cannot exceed either leg; same-player and shared-driver pairs use joint simulation.
9. Ledger: append-only pregame receipt and immutable grading; missing losses are not silently omitted.
10. Governance: no change to fitted weights, calibration lifecycle, publication authority, certification, or execution controls.

## Build sequence

- Step 1: inspect and reuse existing player identity, roster, prop, pick-ledger, and Elite-Plus modules before adding storage.
- Step 2: implement the registry schema and canonical player crosswalk with tests.
- Step 3: implement role-tag eligibility and dynamic roster refresh.
- Step 4: implement player-market snapshots and exact-line distributions.
- Step 5: implement fingerprint computation and failure-path evidence.
- Step 6: connect read-only candidate output to the existing Elite-Plus selector.
- Step 7: chronological replay and forward paper trading (minimum 100 graded plays as a checkpoint, not proof).
- Step 8: independent review and existing protected acceptance.

## Governance

Research-only. No automatic selection publication, no live trading, no orders, no paid data, no production setting changes. Preserve `can_execute=false` and `V17_TERMINAL_REDUCER` as sole terminal authority. Do not alter model weights or calibration based on retrospective Elite records. Existing single-writer, QA, Release Authority, and protected merge controls remain mandatory.
