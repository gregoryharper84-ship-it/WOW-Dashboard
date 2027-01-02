# NBA POINTS opportunity-first challenger: result

**Verdict: NOT_SUPPORTED** by the rules in `PROTOCOL.md`, pushed in `e80cd257` before the run. Five of six pass; H5 (calibration slope) fails at 0.778 against a floor of 0.80. Research only, wired to nothing, `can_execute=false`.

Retrospective holdout, 2026-12-01 to 12-30: 1,940 starter games, 194 games, synthetic lines (not market lines).

| | Challenger | #3423 | Difference (95%, by date) |
|---|---|---|---|
| CRPS | 3.666 | 3.775 | -0.109 (-0.154 to -0.066) |
| Brier | 0.2397 | 0.2481 | -0.0084 (-0.0123 to -0.0050) |
| Mean absolute error, points | 5.23 | 5.42 | |

Sensitivity, development block (9,310 starter games). CRPS lost when a group is removed and the model refitted: opportunity 0.338, minutes 0.077, role 0.061, conversion 0.008, matchup 0.003, game script 0.006 (interval includes 0).

**Used real offers, descriptive only:** 41 graded props in 31 games. Challenger 0.2287, #3423 0.2139; on the 36 with a two-sided price, challenger minus book -0.0046 (-0.0259 to +0.0151). Far too few to rank the three.

**After the run (post hoc, changes no rule).** Slope 0.899 (0.809 to 0.985) in development and 0.778 (0.666 to 0.919) in the holdout, so the model is overconfident in both. In the holdout, sides stated at 65-70% won 60% (264).

**Limits.** December was partly seen through #3423. Past starters come from the final box score, not a stored pregame lineup. The author built and ran this; it is not independent review.

Files: `artifact.json`, `benchmark_3423_points.json` (copied unchanged), `develop_report.json`, `fit_report.json`, `holdout_report.json`, `used_offers_summary.json`. Boxes: SportsDataverse `player_box_{2024..2027}.parquet`; digests in `fit_report.json`.

Run from `scripts/`: `nba_opportunity_points_refit.py develop|fit|holdout --boxes DIR`. DIR holds the files renamed `pb_{season}.parquet`.
