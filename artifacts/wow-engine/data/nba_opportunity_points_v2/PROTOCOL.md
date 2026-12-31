# NBA POINTS opportunity-first version 2: forward protocol (Class C, research only)

Incident #1988. Greg approved this build with ChatGPT as the independent reviewer on 2026-12-31. The #3424 hold, #3423, and version 1's artifact and NOT_SUPPORTED verdict stay as they are. `can_execute=false`.

**Status: PROPOSED. No forward row counts until the reviewer accepts this file and the artifact digest in `fit_report.json`.**

## Change from version 1
Version 1 was overconfident. Version 2 has the same coefficients and simulation; the two-way odds are tempered by 0.89. P(MORE) = 1 / (1 + ((1-p)/p)^0.89) on non-push outcomes, and the push probability is unchanged.

- Fitted on 9,310 out-of-sample starter games, 2025-12-01 to 2026-04-12, at the ten-game-average line. That is the line rule H5 used.
- December 2026 was not used to choose or fit anything, and version 2 is not scored on it. The author had already seen version 1's December result, so a December score would prove nothing.
- Known before the forward test: the gain is small and not proven. Fitted on December-January and applied to February-April, Brier changed by -0.0001 (95% -0.0007 to +0.0005).
- Rejected: levelling off the effect of missing starters (two forms). Neither beat version 1 beyond chance.

## A forward row
1. One player and game: the latest capture before the official tip, chosen without looking at any result.
2. Both teams' five starters are stored in that capture as `confirmed`, distinct, mapped to known players, with source time and digest. Four, six, expected, overlapping, unknown or changed starters are typed holds (`confirmed_five` checks one side).
3. The version 2, version 1 and #3423 forecasts and the two-sided price are stored before tip.
4. It ends exactly once: graded, push, void or typed hold.

**Not possible today:** production snapshots store only the target player's own status. A separate Class B change must store all ten starters from the lineup response already fetched, with no new provider call.

## Test
First 400 graded props: fit the calibrator and lower bound. Next 800: read once, no early look. 95% intervals resample games.
- F1 Brier below 0.25, F2 below #3423, F3 below the two-sided no-vig price: each upper limit under 0. Without F3 there is no edge claim.
- F4 calibration slope 0.8 to 1.2 and mean P(MORE) within 0.03 of the MORE rate.
- F5 props with a calibrated lower bound of at least 0.65 win at least 65%.
- F6 every opened row reconciles.
- F7 version 2 is not worse than version 1: upper limit of the Brier difference at most 0.001.

All pass: goes to independent certification. Any fail: NOT_SUPPORTED. Neither activates or publishes anything.

## Questions for the reviewer
1. Accept, change or reject the forward rules, including the sample sizes, before any row counts.
2. Is one temper, fitted at one kind of stand-in line, acceptable, or should the 400-prop block do all calibration?
3. Declare any part your provider had in building the NBA prop collectors or models.
