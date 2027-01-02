# NBA prop rolling refit: protocol (Class C, research only)

Written and pushed before the graded test was run. Incident #1988.

**Question.** Does a model fitted on strictly-prior rolling form beat the served artifact, whose player means are frozen at 2026-09-21, on real quoted lines?

**Data.** SportsDataverse ESPN player box scores for seasons 2025, 2026 and 2027 (sha256 in the report). Regular season and playoffs; All-Star and play-in rows are left out. A game counts when minutes > 0.

**Inputs.** Only what a stored pregame snapshot already holds: the ten previous played games with minutes and the stat components. Means over 3, 5 and 10 games, minutes over 3 and 10 games, ten-game rate times recent minutes, and the ten-game standard deviation. The line, the price and the date are never inputs.

**Model.** One ridge regression per stat, target = the stat total (the sum for combination stats, so components stay dependent). Spread is a linear function of the mean. The error shape is the empirical library of standardized residuals. P(MORE), P(LESS) and P(PUSH) are exact sums over that library.

**Blocks, by game date, starters only.**
- Fit: season 2025-26.
- Tune: 2026-10-20 to 2026-11-30. Chooses the ridge penalty from 1, 10, 100, 1000 by CRPS, and supplies the residual library.
- Check: 2026-12-01 to 2026-12-07. Distribution only, no lines.
- Graded test: stored PropLine offers from 2026-12-08, scored from each snapshot's own stored games.

**Primary test.** PRA, last capture before tip, one line per player and game, player started, pushes left out. 95% intervals resample whole games (4,000 draws, seed 20261230).

**SUPPORTED for a forward shadow** only if all three hold:
1. Brier minus the frozen model: upper limit below 0.
2. Brier below 0.2500.
3. Mean P(MORE) within 0.04 of the MORE rate.

Otherwise NOT_SUPPORTED. Nothing is tuned after the graded test is read. POINTS and the no-vig book price are reported for context only; the price never enters the model.

**Known limit.** The author already saw frozen-model results on 337 of these PRA props on 2026-12-30. Offers without an outcome in that run are reported separately. A pass here permits a forward shadow, not certification, promotion or publication. `can_execute=false`.
