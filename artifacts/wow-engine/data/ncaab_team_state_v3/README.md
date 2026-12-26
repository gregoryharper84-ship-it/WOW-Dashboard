# NCAAB team state V3: second forward-evidence track (Class C, research only)

**Cause.** V2 has four features that count every game since the corpus began (`games_prior` and
`games_since_structural_change`, home and away). Training mean about 53, 2026-27 about 160: 3.5 to 4.1
training standard deviations out. The calibration block shows only +0.9 pt bias, so a point calibrator
fitted there could not have corrected it.

**Change.** Those four features are removed. Same rows, chronological 60/20/20 split, solver and calibrator
selection (identity was selected). One variant was run; acceptance rules were fixed first
(protocol sha256 `ee94d2bbd43d19fac97163e837e096ee6b9d92b26dffaf3cf6c6bc3c8df0bbe2`).

| Block | n | Brier V1 | Brier V2 | Brier V3 | V3-V1 [95%, by date] | Bias V2 | Bias V3 | V3 gate |
|---|---|---|---|---|---|---|---|---|
| 2025-26 test | 5,629 | 0.1941 | 0.1901 | 0.1880 | -0.0062 [-0.0084, -0.0040] | +3.4 pt | +1.1 pt | PASS |
| 2026-27 to 12-21 16:37Z | 2,351 | 0.1665 | 0.1588 | 0.1591 | -0.0073 [-0.0107, -0.0039] | +5.0 pt | +2.8 pt | PASS |

V3 vs V2 in 2026-27: +0.0004 [-0.0032, +0.0035], no difference. Scoring V3 on a two-season history instead of
the full one is worse (+0.0017 [+0.0005, +0.0030]), so live scoring loads every season since 2022.

**Limits**
- The cause was found by looking at 2026-27, so neither block is an independent check. Only new live games are.
- V3 still leans about 2.8 pt high in 2026-27. On those games its lower bound clears by only 0.2 pt.
- The author is Claude; this is not an independent review.
- Games from 2026-12-21T16:37:53Z on (the sealed blind test) were dropped on load and never scored.

Rebuild (Python 3.11, numpy 2.4.6, scikit-learn 1.9.1, `OPENBLAS_CORETYPE=Haswell`):
`python -m v17.ncaab_team_state_track bc8c33ca6b2ca2b54c24483814ca480f19d3e3ac OUT_DIR`
