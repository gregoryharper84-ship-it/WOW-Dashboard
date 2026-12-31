# NBA POINTS opportunity-first challenger: protocol (Class C, research only)

Incident #1988. Written and pushed with the frozen artifact before any December 2026 result was scored by this model.
The #3424 scoring hold stays. #3423 stays unchanged as the benchmark. `can_execute=false`.

**Question.** Does modelling minutes, attempts and conversion separately predict points better than the #3423 rolling model, and then better than the book?

## Model
1. Minutes: recent, season and as-starter minutes, spread, fouls.
2. Attempts per minute for twos, threes and free throws.
3. Conversion for each kind, shrunk toward the league.
4. Every step also reads role (usual starters missing tonight, their minutes and shots, co-starters' shot volume), matchup (opponent's allowed attempts by position and allowed percentages) and game script (expected margin and total from earlier scores, rest, back-to-back, home).
5. 4,000 seeded draws per player-game (seed 20261231 with event and player id), so a row's result does not depend on run order.

The book line, price and implied probability are never inputs.

## Input integrity
- A game on day D uses only games on earlier days, the schedule, and that game's ten confirmed starters. A test changes same-day and later results and requires identical features.
- ESPN "did not play" reasons are not used: they are published after the game.
- **Limit.** For past games the ten starters come from the final box score. That stands in for the confirmed lineup, which is normally public before tip, but it is not proof of what was known then. Forward rows need a stored pregame lineup.
- A missing input is a typed `MODEL_INPUTS_INSUFFICIENT` hold. There is no league-average fallback for a player.

## Blocks
| Block | Dates | Use |
|---|---|---|
| Warm-up | 2023-24 | history only |
| Development | 2024-25 fit, 2025-10-21 to 11-30 tune, 2025-12-01 to 2026-04-12 check | ridge penalty and design; already read |
| Fit | 2024-10-22 to 2026-06-30 | coefficients |
| Tune | 2026-10-20 to 11-30 | spread, over-dispersion, scale |
| Retrospective holdout | 2026-12-01 to 12-30 | one run |
| Forward test | after the conditions below | the only untouched test |

**The holdout is not untouched.** #3423 already reported POINTS results on parts of December, and its post-game finding about role changes shaped this design. A pass permits a forward test. It is not certification.

## Retrospective rules (starters with ten prior games; 95% intervals resample dates, 4,000 draws)
Lines here are synthetic: the ten-game average rounded down plus 0.5. They are not market lines, so these rules say nothing about beating a book.
- H1 CRPS minus #3423: upper limit below 0.
- H2 Brier minus #3423: upper limit below 0.
- H3 Brier minus a constant 0.25: upper limit below 0.
- H4 mean P(MORE) within 0.02 of the MORE rate.
- H5 calibration slope between 0.8 and 1.2.
- H6 regression protection: no listed subgroup is significantly worse than #3423 on CRPS.

All six pass: SUPPORTED_FOR_FORWARD_TEST. Otherwise NOT_SUPPORTED. Nothing is changed after the run.

## Stored real offers (used, descriptive)
The latest capture before tip is chosen before any outcome is read. Pushes, voids and holds are counted separately. No rule depends on this table. Row-level quotes are licensed and are not published here; the summary carries the table's sha256.

## Forward test (proposed; the independent reviewer accepts or changes it before the first row counts)
**Opens only when** (a) a reviewer who did not build this accepts the protocol and artifact digest, and (b) each pregame snapshot stores all ten confirmed starter ids with source time. Today a snapshot stores only the target player's own status.
- One line per player and game: the latest capture before tip with a confirmed lineup. The forecast is stored before tip.
- First 400 graded props fit the calibrator and the lower bound. The next 800 are the test, read once. No early look, no replacement rows.
- Size: with a standard deviation of 0.10 in the paired Brier difference, 800 props detect 0.010 with 80% power if props were independent. Props in one game are not, so intervals resample games.
- F1 beats a constant 0.25, F2 beats #3423, F3 beats the two-sided no-vig book price: each upper 95% limit below 0. F3 is the superiority claim; without it there is no edge claim.
- F4 calibration slope 0.8 to 1.2 and mean P(MORE) within 0.03 of the MORE rate.
- F5 props whose calibrated lower bound is at least 0.65 win at least 65%.
- F6 every opened row ends exactly once: graded, push, void or typed hold.

A pass goes to independent certification. It does not activate or publish anything.

## Later stages
Rebounds and assists start after the POINTS holdout is read, each with its own frozen artifact and protocol. Combination markets come last. They draw components from one shared minutes path with fitted dependence and are never sums of separate probabilities.
