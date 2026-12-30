# NBA prop rolling refit: result

**Verdict: NOT_SUPPORTED.** The refit removes most of the served model's error but does not beat a coin flip on real PRA lines. It is not registered, wired or served.

Rules: `PROTOCOL.md`, pushed in `b983541f` before the graded test. Full numbers: `graded_report.json`.

| PRA, 432 props, 82 games, MORE won 53.7% | Brier | mean P(MORE) | 70%+ side won |
|---|---|---|---|
| Served model (frozen means) | 0.3017 | 0.371 | 99 of 191 |
| This refit | 0.2559 | 0.485 | 30 of 54 |
| Constant 50% | 0.2500 | 0.500 | |
| Book, no-vig (429 priced props) | 0.2480 | 0.498 | |

95% intervals, resampled by game: refit minus served -0.0714 to -0.0212; refit minus coin flip -0.0055 to +0.0175.

| Rule | Result |
|---|---|
| Beats the served model | pass |
| Brier below 0.2500 | **fail** (0.2559) |
| Mean P(MORE) within 0.04 of the MORE rate | **fail** (0.052) |

- On the 121 props whose outcome was not seen in the earlier replay: 0.2583 against 0.2908 for the served model.
- POINTS: 0.2152 against 0.2477, but on 33 props only. Too few to judge.

## Checks and limits
- 579 of 581 comparable outcomes agree. The other two offers are one player-game (Donovan Clingan, 12-17), where the sources differ by 1 PRA.
- Held offers: 63 where the player did not start, 217 without a unique final. Most of those carry a team tag in the name, such as "Klay Thompson (MIA)", or are games not yet played. A later run that strips the tag grades 437 PRA props: 0.2564, same verdict.
- One three-week window. The author built and ran this; it is not independent review. These offers are used and cannot serve as an untouched test again.

## After the test (post hoc, not a rule)
The refit loses where the book's line is well above the player's recent form. When the line was at least 4 PRA above the model mean, the model gave MORE 26% and it won 45% (49 props). Recent form alone probably misses role changes, for example when a teammate is out. The next version needs that input and a new test on offers captured after it is frozen.
