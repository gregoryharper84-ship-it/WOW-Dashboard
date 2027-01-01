# NBA POINTS opportunity-first version 2

**Status: HOLD, not tested forward. No verdict.** Whole-number lines were corrected on 2026-12-31. Research only, wired to nothing. Rules: `PROTOCOL.md`, revision 3; its open questions are for the reviewer.

Calibration slope of version 1 on 2025-26 games, by stand-in line (1.0 is ideal; below 1 is overconfident):

| Line | Slope | Best temper |
|---|---|---|
| Ten-game average | 0.90 | 0.89 |
| 3 points lower | 0.93 | 0.93 |
| 3 points higher | 0.94 | 1.00 |
| #3423 centre | 0.94 | 0.96 |

The overconfidence is mild and general. Missing teammates did not explain it: that pattern was absent in February-April.

`select_report.json` holds every candidate tried, including the rejected ones. Run from `scripts/`: `nba_opportunity_points_v2_refit.py select|fit --boxes DIR`.
