# NBA POINTS opportunity-first version 2: forward protocol, revision 2 (Class C, research only)

Incident #1988. Revised 2026-12-31 after review 8259039007. The #3424 hold, #3423, and version 1's artifact and NOT_SUPPORTED verdict stay as they are. `can_execute=false`.

**Status: HOLD. No forward row counts until an independent certifying reviewer accepts this file, the code commit and the artifact digest in `fit_report.json`.** ChatGPT's review is technical only; it disclosed earlier work on these models.

## Model
Version 1's coefficients and simulation. The odds of reaching each whole total are tempered by 0.89: S(k) = T(P(points >= k)). Everything comes from S.

- Over a line L: S(floor(L) + 1). Under: 1 - S(ceil(L)). Push: what remains, so push at 15 is S(15) - S(16).
- Revision 1 tempered only non-push outcomes, so over 15 and over 15.5 differed although both mean 16 or more. Only whole-number lines change; the artifact and every half-point result do not.
- 0.89 is a frozen research hypothesis, not a calibration. It was fitted on 9,310 out-of-sample starter games (2025-12-01 to 2026-04-12) at a stand-in line. Fitted on December-January and applied to February-April, Brier changed by -0.0001 (95% -0.0007 to +0.0005).
- No more fitting or scoring on historical data, December 2026 included.

## Which rows count
1. **Game:** every NBA game whose tip is after the opening time recorded at acceptance.
2. **Capture:** the FIRST stored POINTS capture taken 60 to 5 minutes before the official tip in which all ten starters are stored as `confirmed`, distinct and mapped, with source time and digest. Later captures never replace it.
3. **Offer:** the book, line and both prices in that capture, with a quote time no more than 10 minutes before it. If a player has several offers there, take the line whose no-vig over probability is closest to 0.50; then the lower line; then the alphabetically first book.
4. **One row per player and game,** starters only.
5. **Frozen before tip:** version 2, version 1 and #3423 forecasts, the no-vig price, all inputs and one SHA-256 of the row, in an append-only record. All three models use the same line and the same rows.
6. **Exclusions:** every player with an offer in the window gets a row ending once as graded, push, void or a typed hold with its reason. If any of the three forecasts is missing, the row is a hold for all three.

## Outcomes
- **Target:** official NBA full-game points, overtime included, from the final box score. Corrections count for 48 hours after the game.
- **Push:** points equal the line. Left out of F1 to F5 and F7. Push forecasts are reported separately against the push rate.
- **Void:** zero minutes, or the game is postponed or not completed. Never counted as a loss or a push.
- **Primary forecast:** P(over) / (P(over) + P(under)), compared with the no-vig over price.

## Two blocks
- **Block A, calibration:** at least 400 graded rows, ending with the last game of the date that reaches 400. The only data used to fit the calibrator: two-parameter logistic on the primary forecast's log-odds. The lower bound is the 5th percentile of that calibrator refitted on 2,000 resamples of dates.
- **Lock:** the calibrator, bounds, code and this file are committed with digests before the next date's first tip.
- **Block B, test:** at least the next 800 graded rows, ending the same way. Read once. No early look, no replacement block.
- 400 and 800 are minimums. If block B's interval for F1 is wider than 0.02 in total, the result is INSUFFICIENT_EVIDENCE.

## Tests on block B
Intervals are 95%, resampling whole dates (10,000 draws), so players in one game and games on one date stay together. The same rows are used for all paired tests. F1, F2, F3 and F7 use the uncalibrated primary forecast.

- **F1** Brier below 0.25; **F2** below #3423; **F3** below the no-vig price. Each upper limit under 0. Without F3 there is no edge claim.
- **F4** calibrated slope 0.8 to 1.2, and mean calibrated probability within 0.03 of the over rate.
- **F5** rows whose chosen side has a calibrated lower bound of at least 0.65: the one-sided 95% lower confidence limit of their win rate, resampling dates, must be at least 0.65. Needs an effective sample of at least 100 (rows divided by the date-clustering design effect, never below 1) over at least 20 dates. Fewer, or none, is HOLD: `LOWER_BOUND_COHORT_TOO_THIN`.
- **F6** every opened row reconciles to one ending.
- **F7** not worse than version 1: upper limit of the Brier difference at most 0.001.

All pass: goes to independent certification. Any fail: NOT_SUPPORTED. Any thin sample: HOLD. None of these activates or publishes anything.

## Open dependencies
- Ten-starter evidence is stored by #3431. It is not yet proven on a live game.
- Forecasts before tip need a separate, reviewed recorder. None exists, and none is wired here.
- A certifying reviewer independent of both Claude and ChatGPT must be named.
