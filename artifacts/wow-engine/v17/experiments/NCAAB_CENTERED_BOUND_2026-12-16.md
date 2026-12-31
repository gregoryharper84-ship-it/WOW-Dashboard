# NCAAB lower-bound table: centered-interval challenger (#1391)

Class C research. Nothing in production changes. Protocol fixed in `5411c83` before any result.

## Problem

`NCAAB_SELECTED_WILSON_LB_V1` gives every forecast in a bin the same interval. Forecasts near a bin edge
then fall outside their own interval. The shared certificate rules hold such a game, even with a certificate.

| Games | n | Lower bound above forecast | Upper bound below forecast | Held |
|---|---|---|---|---|
| Untouched test block (2025-26) | 5,629 | 254 | 908 | 21% |
| 2026-27 to date | 1,951 | 81 | 355 | 22% |
| Graded live captures (production) | 243 | 11 | 53 | 26% |

## Result: NOT_SUPPORTED

The challenger keeps the frozen bins and applies each bin's margins to the forecast itself.

| Check, fixed in advance | Result |
|---|---|
| No interval excludes its own forecast | pass |
| Hit rate minus mean lower bound at least 0 (test +0.0229, 2026-27 +0.0394) | pass |
| 95% lower limit of that gap above the gate floor of -0.03 (+0.0098, +0.0240) | pass |
| No band of 50+ games with a bound above the hit rate's Wilson upper limit | pass |
| Worst top-bin gap no lower than the incumbent's | **fail: +0.0124 against +0.0207** |

The failing check counts a tighter bound as worse. In that band the mean bound is 0.9671 and the hit rate is
0.9795 (440 games). The rule was set in advance, so the decision stands.

## Post hoc: the wider side of both intervals

Added after the result above, so it is a proposal, not a supported finding. `lower = min(old, centered)` and
`upper = max(old, centered)`.

- Its lower bound is never above the current one, for any forecast. A gap measured on the current table is
  therefore a floor for it, whatever the results say.
- Every forecast is inside its interval with the bin's margin on both sides.
- Gap: test +0.0302, 2026-27 +0.0470. On the 243 graded live captures +0.0430, against +0.0375 today.
- Cost: the mean lower bound drops from 0.6743 to 0.6685.

It would let the 21-26% of games above reach the later gates once a certificate exists. That is why it needs
independent review.

## For the reviewer

1. Is the wider interval acceptable for certification, or is a new table required?
2. Where it is applied matters. The gate leaves out captures made under another table id, so a new id would
   restart the live count (243 of 200 today). Applying the rule to the stored bound and the same frozen bins
   keeps it, but the certificate reader currently never widens an interval.

## Limits

The test block was already used for the table's overall gap, and the defect was found on 2026-27 forecasts.
Neither is fresh evidence. Three bins have hit rates well under their mean forecast (for example 0.6275 against
0.6865, 765 games). Neither version changes the forecasts themselves.

## Update 2026-12-21: the wider interval on new games, and the served rule

Greg chose the wider interval on 2026-12-21 (option B). `v17/ncaab_served_interval.py` implements it as
`NCAAB_FROZEN_BIN_ENVELOPE_INTERVAL_V1`. The frozen bins, the calibrator id, the stored captures and the
probabilities do not change, so the live count is kept. The input contract version changed, so a certificate
has to name this rule.

Checked on games that started after the rule was committed (`5f812c0e`), with the five V1 checks unchanged:
`SUPPORTED_FOR_REVIEW`.

| | New games (216, 6 dates) | All live games (494, 13 dates) |
|---|---|---|
| Gap, current interval | +0.0364 | +0.0359 |
| Gap, wider interval (95%) | +0.0427 (+0.0215, +0.0802) | +0.0417 (+0.0196, +0.0658) |
| Outside their own interval, before and after | 61, 0 | 139, 0 |

- 114 of the 293 live picks with a lower bound of 0.65 or more were outside their interval. They won 108.
- Two checks are true by construction, and no band reached 50 new games, so the band check says nothing there.
  Two bands reach it on all live games, and pass.
- The incumbent's overall live gap had been seen before this check's rule was written.
- Weak spot: forecasts from 0.584 to 0.666 won 37 of 73 live games, under a mean bound of 0.570 (Wilson 0.395 to
  0.618). The replay bands there won 882 of 1,470.
- Forward gates still measure the stored bound, which is never below the served one.

This is not independent evidence for a certificate: the same author built the table, the reader and this rule.

### After the first independent review (PR comment 7919896805, HOLD)

- **The better gap is arithmetic, not evidence.** The rule can only lower the bound, so the gap can only rise.
  What the live games support is that the bound is not too high overall, for both rules.
- **What the interval claims.** The win rate of a bin's games as a group, not one game. That was already true of
  the frozen table.
- **One bin is weak on live games, for both rules.** Bin 3 (forecasts nearest 0.647) won 18 of 39. Its one-sided
  95% Wilson upper limit is 0.591, under a mean served bound of 0.594 and a frozen bound of 0.601. The other nine
  bins pass that check. In the 7,580-game replay the matching band won 64.0% of 716, over a bound of 0.595.
- **Malformed tables** now fail with a typed code. The served values are identical on 20,632 forecasts.
- **#3258 does not change NCAAB start times.** Every one of the 67,210 source rows for 2022-2027 has a UTC offset,
  so its Eastern-time branch never runs. Start times and the 28,142-row training fingerprint are identical under
  both versions of the code.
- Not checked: a full replay of the frozen model from the stored training rows.

Rerun: `python -m v17.experiments.ncaab_envelope_fresh_games data/wow_ncaab_envelope_fresh_games_v1.json`

## Reproduce

`python -m v17.experiments.ncaab_centered_bound_challenger SOURCE_DIR CANDIDATE.json REPORT.json`

The run stops unless it reproduces the candidate's registered test Brier score and the frozen bins.
Report: `data/wow_ncaab_centered_bound_replay_report_v1.json` (includes source file digests).
