# NCAAB: fit on the same history the live lane uses

Date: 2026-12-15
Issue: #1252
Class: C challenger research only
Production behavior changed: **No**
Verdict: **NOT_SUPPORTED. Keep the frozen model.**

## Question

The live lane gives each game two seasons of history. The frozen model was fitted with every season since 2021-22. Does a model fitted on two-season history beat it?

## Protocol

`PROTOCOL` in `ncaab_matched_history_challenger.py` was pushed in `b26b4f10` before any result was computed. It was run once and has not changed. The frozen model was rebuilt to within 2.5e-14 of its registered parameters. Both models stop learning at the same date (2024-11-19) and are scored on the same live two-season features.

## Result (Brier; negative difference favors the challenger)

| Games | n | Frozen | Matched | Difference | 95% interval |
|---|---|---|---|---|---|
| Pooled | 7,404 | 0.19444 | 0.19372 | -0.00072 | -0.00173 to +0.00025 |
| 2025-26 | 5,500 | 0.19763 | 0.19746 | -0.00017 | -0.00110 to +0.00069 |
| 2026-27 to date | 1,904 | 0.18522 | 0.18291 | -0.00231 | -0.00530 to +0.00037 |

- It fails one of four checks: the pooled interval includes zero.
- The pooled gain is about one fourteenth of the 0.01 minimum for governed review.
- Calibration error is slightly worse pooled (0.0139 to 0.0192), inside the 0.01 tolerance.
- It changes 308 favorites, and 157 of those changes break a correct pick.

## Descriptive only (not part of the decision)

- **Dropping the games-played counters does not help.** It is worse than the matched model (+0.00111, interval +0.00038 to +0.00188) and no better than the frozen model (+0.00039, interval -0.00015 to +0.00092).
- **The counters cause most of the largest swings, not all.** Between live and training history the largest single-game change is 0.346. With only the counters corrected, 0.124 remains.
- **Giving the live lane all seasons of counters is not a fix.** It is worse in 2025-26 (+0.00090, interval +0.00003 to +0.00167) and not clearly better this season.

## Limits

- Both evaluation seasons were already scored for other questions in #1252, so this is not fresh evidence.
- The matched model fits 12,132 games against 16,885, because 2021-22 is history only.
- The 2026-27 result leans toward the matched model but is not conclusive on 1,904 games. Testing it again needs new games and a new protocol version.

## Files

- Report: `data/wow_ncaab_matched_history_replay_report_v1.json`
- Reproduce: `python -m v17.experiments.ncaab_matched_history_challenger SOURCE_DIR REPORT.json`

No candidate was registered. `can_execute=false`.
