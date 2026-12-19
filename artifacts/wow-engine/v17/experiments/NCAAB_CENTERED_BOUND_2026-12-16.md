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

## Reproduce

`python -m v17.experiments.ncaab_centered_bound_challenger SOURCE_DIR CANDIDATE.json REPORT.json`

The run stops unless it reproduces the candidate's registered test Brier score and the frozen bins.
Report: `data/wow_ncaab_centered_bound_replay_report_v1.json` (includes source file digests).
