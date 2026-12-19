# Current-season refit: NHL and NCAAB

Date: 2026-12-15
Issue: #1252
Class: C challenger research only
Production behavior changed: **No**
Verdict: **NOT_SUPPORTED for both sports. Keep the frozen models.**

## Question

Neither trainer loads 2026-27 games. Would a model that learns from this season beat the frozen forward models?

Adding the season to the trainer cannot answer that. The trainer splits 60/20/20 by date and fits only the oldest 60%, so new games land in the untouched test block. The challenger therefore uses a different refit policy: refit every Monday on every earlier game, this season included.

## Protocol

`PROTOCOL` in `current_season_refit_challenger.py` was committed and pushed (`81050d0a`) before any result was computed, and it has not changed since. It was run once. The packaged runner reproduces that run exactly.

Both incumbents were rebuilt first. NHL matches the registered checksum. NCAAB matches the registered parameters within 2.5e-14.

## Results (Brier; negative difference favors the challenger)

| Sport | Games | Incumbent | Challenger | Difference | 95% interval |
|---|---|---|---|---|---|
| NHL, pooled | 1,676 | 0.24539 | 0.24490 | -0.00049 | -0.00110 to +0.00012 |
| NHL, this season | 450 | 0.23917 | 0.23869 | -0.00049 | -0.00179 to +0.00087 |
| NCAAB, pooled | 7,701 | 0.18725 | 0.18671 | -0.00054 | -0.00099 to -0.00008 |
| NCAAB, this season | 2,072 | 0.16851 | 0.16874 | +0.00023 | -0.00095 to +0.00141 |

- NHL fails because the pooled interval includes zero.
- NCAAB fails because the challenger is not better this season.
- Both gains are about one twentieth of the 0.01 minimum for governed review.
- Learning from this season's games, on top of a refit on completed seasons, adds 0.0002 (NHL) and 0.0001 (NCAAB) pooled. Both intervals include zero.

## Counterexamples

The challenger changes the favorite in 88 NHL games, and 40 of those changes break a correct pick. In NCAAB it changes 175, and 86 break a correct pick.

## Post hoc finding: NCAAB serving and training use different history

Not pre-registered. The live lane builds features from two seasons (`NCAABResultFormAdapter._games`); training used every season since 2021-22. Same frozen model, same games:

| Season | Games | Training history | Live history | Difference, 95% interval | Favorite changes | Largest change |
|---|---|---|---|---|---|---|
| 2025-26 | 5,500 | 0.19852 | 0.19763 | -0.00167 to -0.00003 | 215 | 0.254 |
| 2026-27 | 1,904 | 0.18334 | 0.18522 | -0.00020 to +0.00398 | 91 | 0.346 |

The average effect is small and changes sign, but single-game probabilities move by up to 35 points. `home_games_prior_log` and `away_games_prior_log`, which count games across seasons, are the likely cause (not isolated here). #1342 found the same class of problem in the NFL model. This is the better next challenger.

## Data

- SportsDataverse release files; sha256 values are in the report.
- NHL: for all 6 seasons (7,095 games, through 2026-12-15 03:00Z), ids, scores, teams and start times hash identically to `wow_d1_source_events`.
- NHL neutral sites come from `wow_d1_source_events`, because the files omit them.

## Limits

- 450 NHL games this season cannot detect a difference this small.
- NCAAB rows use the training feature convention, so these scores are not the live lane's scores.
- The NHL replay season is the incumbent's own test block. It was untouched by the fit, but it has been looked at before.

## Files

- Report, with both challenger artifacts: `data/wow_current_season_refit_replay_report_v1.json`
- Reproduce: `python -m v17.experiments.current_season_refit_replay SOURCE_DIR REPORT.json`

No candidate was registered. `can_execute=false`.
