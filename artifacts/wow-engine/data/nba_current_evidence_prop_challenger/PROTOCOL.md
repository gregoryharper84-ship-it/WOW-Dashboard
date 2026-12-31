# NBA current-evidence prop challenger: forward protocol

Incident context: #1988. This file is a research protocol for an isolated challenger.
It is not a production change, not a certification, and not an amendment of any
existing acceptance rule. `can_execute=false`.

Status: PREREGISTERED. No forward row counts until a reviewer who did not build
this challenger accepts this file and the frozen artifact hashes in
`method_manifest.json`.

## Question

Does a current-evidence NBA prop challenger, scored only from the target player's
strictly prior box-score log and resolved official identity, produce calibrated
exact-line probabilities that beat a constant 0.25 Brier baseline, the held
frozen-means candidate, and the matched two-sided no-vig market price?

Beating 0.2500 on a point estimate is not sufficient.

## What this protocol does not change

- The production family `NBA_PLAYER_PROP_EMPIRICAL_RESIDUAL_JOINT_V1` stays held
  under `NBA_SCALAR_SCORING_HELD_FROZEN_PLAYER_MEANS`.
- Existing #3423 and #3430 verdicts stay as recorded.
- The #3430 forward protocol keeps its ten-confirmed-starter opening condition
  unless Greg approves a change. This file does not waive that condition.
- V17 terminal authority, publication gates, and `can_execute=false` stay unchanged.

## Model, frozen before any forward row

Family: `NBA_CURRENT_EVIDENCE_MINUTES_RATE_V1`.

1. Resolve the player to one official NBA person id. A verified alias is a display
   name previously stored with that same id. An unknown or ambiguous name is a
   typed hold. There is no league-cohort fallback.
2. Read exactly ten prior games from the stored box-score log. Every game date
   must be strictly before the event date. Minutes must be positive. Game ids
   must be unique. Missing components hold as `MODEL_INPUTS_INSUFFICIENT`.
3. Rate is the ten-game stat total divided by ten-game minutes.
4. Projected minutes are the mean of the three most recent games. This is the
   player's own recent rotation, not a teammate adjustment.
5. The predictive mean is rate times projected minutes.
6. The discrete outcome support is the ten historical totals, shifted by
   predictive mean minus historical mean, then rounded to a non-negative integer.
7. P(MORE), P(LESS) and P(PUSH) are exact counts on that one support.
   MORE is strictly greater than the line. LESS is strictly less. PUSH is equal.
   For integer outcomes, line k and line k+0.5 are the same MORE event.
8. The line, price, and implied probability are not inputs to the mean.
9. Teammate availability, confirmed starters, and role may be recorded when
   present. This frozen method does not use them to move the mean. A later
   method that uses them needs a new family, a new hash, and a new protocol.

No coefficient is fitted on December 2026 offers. Those offers are already used
by earlier research and cannot be an untouched test.

## Forward row

A row counts only when all of the following are stored before tip:

- official event id, official player id, stat, exact line, and both sides' prices
- the snapshot capture time, strictly before official tip
- the ten prior games used by the scorer
- the frozen method hash and identity-registry hash

Latest-before-tip selection is fixed before any outcome is read. One line per
player, game, and stat. Pushes, voids, and typed holds are separate terminals.
Every opened row ends exactly once.

## Sample size and untouched split

These are minimums for this challenger. They do not replace a stricter rule that
already applies to another candidate.

- First 400 graded props: calibration and lower-bound fit only.
- Next 800 graded props: read once. No early look and no replacement rows.
- Props in one game are dependent. Intervals resample games, 4,000 draws, seed
  fixed in the manifest before the first forward row.
- With a paired Brier-difference standard deviation of 0.10, 800 independent
  props detect a 0.010 difference at about 80% power. The game-clustered
  effective sample must be reported. If the effective sample cannot support the
  claimed interval, the result is a typed hold, not a pass.

## Rules, all required

95% intervals. Each superiority claim needs its upper limit below 0.

- F1 Brier minus 0.25.
- F2 Brier minus the held frozen-means candidate, on the same rows.
- F3 Brier minus the matched two-sided no-vig price, on the same priced rows.
  Without F3 there is no market-relative claim.
- F4 calibration slope between 0.8 and 1.2, and mean P(MORE) within 0.03 of the
  MORE rate. The slope interval must be reported.
- F5 among props whose calibrated lower bound is at least 0.65, the win rate's
  one-sided lower confidence bound is at least 0.65. An empty or thin group is
  a typed hold. A raw hit fraction alone does not pass.
- F6 every opened row reconciles: graded, push, void, or typed hold.

All pass: eligible for independent certification review. Any fail: NOT_SUPPORTED.
Neither result activates, ranks, publishes, or executes anything.

## Reviewer

The builder cannot certify this artifact. A separate qualified reviewer must
validate the frozen hashes and the untouched forward results before any
certification claim.
