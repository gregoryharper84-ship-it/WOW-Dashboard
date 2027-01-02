# NBA POINTS opportunity-first version 2: forward protocol, revision 3 (Class C, research only)

Incident #1988. Revision 3, 2027-01-01: names the offer table, fixes when results are final and when each block starts, and defines ties and decision order. No forward row existed. Model, artifact, thresholds and block sizes are those of revision 2. The #3424 hold, #3423, and version 1's artifact and NOT_SUPPORTED verdict stay as they are. `can_execute=false`.

**Status: HOLD. No forward row counts until an independent certifying reviewer accepts this file, the code commit and the artifact digest in `fit_report.json`.** ChatGPT's review is technical only; it disclosed earlier work on these models.

## Model
Version 1's coefficients and simulation. The odds of reaching each whole total are tempered by 0.89: S(k) = T(P(points >= k)). Everything comes from S.

- Over a line L: S(floor(L) + 1). Under: 1 - S(ceil(L)). Push: what remains, so push at 15 is S(15) - S(16).
- Revision 1 tempered only non-push outcomes, so over 15 and over 15.5 differed although both mean 16 or more. Only whole-number lines change; the artifact and every half-point result do not.
- 0.89 is a frozen research hypothesis, not a calibration. It was fitted on 9,310 out-of-sample starter games (2025-12-01 to 2026-04-12) at a stand-in line. Fitted on December-January and applied to February-April, Brier changed by -0.0001 (95% -0.0007 to +0.0005).
- No more fitting or scoring on historical data, December 2026 included.

## Which rows count
1. **Game:** every regular-season, play-in and playoff game whose official tip is after the opening time recorded at acceptance.
2. **Capture:** the FIRST row of `wow_v17_nba_points_offer_boards` (by `received_at`, then `board_sha256`) received 60 to 5 minutes before the official tip, whose `lineup_sha256` equals the `source_sha256` of a `status = CONFIRMED` row for the same game in `wow_v17_nba_confirmed_lineups` (ten distinct starters). Later boards never replace it. The older one-player snapshots never count: the collector chose that player.
3. **Offer:** a `MATCHED_STARTER` offer on that board with lineup status `confirmed`. Offers in `excluded` or with an identity hold are never used and never matched later by hand. The no-vig price divides each side's implied probability by their sum. If a player has several offers, take the line whose no-vig over probability is closest to 0.50; then the lower line; then the alphabetically first book.
4. **One row per player and game,** starters only.
5. **Frozen before tip:** version 2, version 1 and #3423 forecasts, the no-vig price, all inputs and one SHA-256 of the row, in an append-only record. All three models use the same line and the same rows.
6. **Exclusions:** each of the ten starters gets a row ending once as graded, push, void or a typed hold with its reason. If any of the three forecasts is missing, the row is a hold for all three. A starter with no usable offer is a hold, `NO_USABLE_OFFER`. A game with no qualifying board is listed once with its reason.

## Outcomes
- **Target:** official NBA full-game points, overtime included, from the official final box score.
- **Final result:** the first official final box score fetched at or after the official tip plus 54 hours (48 hours after the longest plausible game). Later corrections are logged and never change a row. None within 7 days of the tip: hold, `RESULT_UNAVAILABLE`.
- **Push:** points equal the line. Left out of F1 to F5 and F7. Push forecasts are reported separately against the push rate.
- **Void:** zero minutes, or the game is postponed, suspended or not completed by its final-result time. Never counted as a loss or a push.
- **Primary forecast:** P(over) / (P(over) + P(under)), compared with the no-vig over price.

## Two blocks
A date is the NBA schedule date (US Eastern). Only graded rows count toward 400 and 800; holds, pushes and voids do not. A date closes when every row on it and on all earlier dates has ended, from final results or a hold.

- **Block A, calibration:** from the opening to D, the first date that closes with at least 400 graded rows in total. The only data used to fit the calibrator: two-parameter logistic on the primary forecast's log-odds. It is refitted on 2,000 resamples of dates. The lower bound is the 5th percentile for the over side, and 1 minus the 95th percentile for the under side.
- **Watermark W:** the time D closes: 54 hours after its last tip, or later, up to 7 days, if a result is missing.
- **Lock:** after W and before W plus 72 hours, the calibrator, bounds, analysis code and this file are pushed with their digests. The push time on GitHub is the proof.
- **Gap:** dates after D and before block B. Rows are recorded as usual but never used to fit, tune, test or decide anything. Only their counts and endings are reported.
- **Block B, test:** starts on the first date whose first tip is at or after W plus 72 hours, whatever the gap rows show. If the lock was not pushed by then, the test ends as HOLD: `LOCK_MISSED`. A new start needs a new reviewed revision.
- Block B is at least the next 800 graded rows, ending the same way, and is read once after its own watermark. No early look, no replacement block. Until then only row counts may be seen, not scores or results by model.
- 400 and 800 are minimums. If the season ends first, or block B's interval for F1 is wider than 0.02 in total, the result is INSUFFICIENT_EVIDENCE.

## Tests on block B
Intervals are 95%, percentile method, resampling whole dates (10,000 draws, numpy `default_rng(1988)`, one set of draws for all tests), so players in one game and games on one date stay together. The same rows are used for all paired tests. F1, F2, F3 and F7 use the uncalibrated primary forecast.

- **F1** Brier below 0.25; **F2** below #3423; **F3** below the no-vig price. Each upper limit under 0. Without F3 there is no edge claim.
- **F4** calibrated slope 0.8 to 1.2, and mean calibrated probability within 0.03 of the over rate.
- **F5** the chosen side is the one with the higher calibrated lower bound; an exact tie is not chosen. Rows whose chosen side has a calibrated lower bound of at least 0.65: the one-sided 95% lower confidence limit of their win rate, resampling dates, must be at least 0.65. Needs an effective sample of at least 100 (rows divided by the design effect: the date-resampled variance of the win rate over p(1-p)/n, never below 1, and 1 if p is 0 or 1) over at least 20 dates. Fewer, or none, is HOLD: `LOWER_BOUND_COHORT_TOO_THIN`.
- **F6** every opened row reconciles to one ending.
- **F7** not worse than version 1: upper limit of the Brier difference at most 0.001.

Decide in this order: F1 interval too wide, INSUFFICIENT_EVIDENCE; any fail, NOT_SUPPORTED; F5 too thin, HOLD; all pass, goes to independent certification. All seven must pass, so testing seven rules does not raise the chance of a false pass. None of these activates or publishes anything.

## Open for the reviewer (not changed by the author)
- **F4 may be unfair at these sizes.** Simulated pass rate of a perfectly calibrated model, for forecast log-odds spreads of 0.2 to 0.8 and independent rows: 17% to 51% with 400 and 800 rows, 34% to 81% with 1,000 and 2,000, 53% to 96% with 2,000 and 4,000. Dependence within a date would make it worse. Run `scripts/nba_opportunity_points_f4_power.py`. F4 has no interval.
- **400 and 800 may cover too few dates.** They were set when about 4 rows a day were stored. A board can hold all ten starters, so a day could now give 50 or more rows. Block B might then end in under 20 dates, where F5 is always too thin and resampling dates is weak. Both blocks may need larger sizes and a minimum number of dates.
- **F5 may stay thin.** The offer rule picks the line nearest 50/50, so few rows may reach a lower bound of 0.65.
- **F3 is demanding.** With the spread seen on 36 used offers (0.074), 800 independent rows give about 80% power only for a Brier gain near 0.007 over the no-vig price.

## Open dependencies
- Ten-starter evidence (#3431) and offer boards (#3440, #3444) are live and were read back on real games of 2026-12-31. None of those rows counts.
- Forecasts before tip need a separate, reviewed recorder. None exists, and none is wired here.
- A certifying reviewer independent of both Claude and ChatGPT must be named.
