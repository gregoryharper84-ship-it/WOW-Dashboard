# WOW V17 PropsMadness Candidate Intelligence 2.0

skill_id=WOW_V17_PROPSMADNESS_CANDIDATE_INTELLIGENCE_2_0
status=PROPOSED_PENDING_INDEPENDENT_QA
default_sports=NFL,NBA,WNBA,MLB
propsmadness_supported_sports=NFL,NBA,WNBA,MLB
can_execute=false
execution_rule=DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS
terminal_authority=V17_TERMINAL_REDUCER
probability_authority=GOVERNED_BACKEND_ONLY

## Mission and separation of duties

PropsMadness is the candidate discovery and visible-offer evidence surface. WOW V17 owns identity reconciliation, fitted scoring, calibration, candidate admission, ranking and portfolio construction. Never let a PropsMadness sort, hit-rate badge, filter or suggested pick determine the WOW prediction.

This skill applies as the default research architecture only to the PropsMadness-supported leagues NFL, NBA, WNBA and MLB. It does not assert PropsMadness support for NHL, soccer, tennis, NCAAF or NCAAB. Other sports remain on their own supported WOW acquisition/scoring routes.

The workflow has eight stages:
1. Full-board acquisition and reconciliation.
2. Exact candidate normalization and identity.
3. Historical distribution analysis.
4. Opportunity and role intelligence.
5. Matchup and personnel intelligence.
6. Availability and line-value intelligence.
7. Controlling fitted specialist scoring and calibration.
8. Portfolio optimization and postgame learning.

No stage may silently discard an acquired row. Every row must be scored, held, rejected, unsupported or explicitly unreadable with a reason.

## 1. Full-board acquisition

- Acquire the entire visible supported-league board, including every game, player, market, exact line, period, direction, projection type and source capture.
- Do not use L10, PropsMadness ranking, player popularity, matchup grade or team balance to prune the source universe.
- Preserve capture timestamp, source URL/page, board identity, provider/platform, event identity and raw offer text.
- Reconcile source-row counts to normalized candidate counts; account for duplicates, unreadable rows, unsupported markets and failed captures.
- PropsMadness visible offers are evidence, not proof of WOW model qualification.
- Never claim full-board completion without an independently reconciled acquisition receipt and terminal accounting.

## 2. Exact candidate normalization

Canonical identity must bind at minimum:
- league/sport;
- official event ID and event start;
- official player/athlete ID;
- market/stat and exact period;
- exact numeric line and MORE/LESS settlement direction;
- provider/platform, projection type and settlement rule;
- source capture time and immutable snapshot identity.

A changed line, period, player, event, projection type or settlement rule is a new candidate requiring fresh scoring. Do not interpolate or substitute adjacent lines. Keep PrizePicks lines separate from PropsMadness sportsbook prices and third-party projection lines.

## 3. Historical distribution analysis — no L10-first ranking

Use verified, completed, comparable game logs for L5, L10, L15 and Season. L5 is recent role/workload context; L10 is recent production; L15 is an expanded sample; Season is the baseline.

For every window report sample size, wins/losses/pushes/voids, mean, median, population standard deviation, min/max, P10/P90 and exact-current-line descriptive hit rate with Wilson 95% interval. Bind all history to exact player, market, period and settlement semantics. Deduplicate game IDs. Exclude unverified, incomplete, wrong-market and non-comparable records.

The four windows are context side by side, not competing rank lists. L10 is never the default primary sort. Hit rates are descriptive evidence, not fitted probabilities. Means and average cushion are not sufficient without distribution shape and workload context.

### Exact-line sensitivity

For the exact current line, compute descriptive historical outcomes at the current line and adjacent supported ticks. Label every result as historical sensitivity, not a prediction. Never use adjacent-line results as evidence that the current line has already been scored.

## 4. Opportunity and role intelligence

Estimate the opportunity distribution before interpreting production. Record source, capture time, expected workload distribution, role stability, role changes and uncertainty. Use sport/market-appropriate denominators:

### NFL
- QB: dropbacks, attempts, pressure, protection, completion depth, scramble/design-run split and possession/game-script scenarios.
- RB: carries, snap share, routes, targets, red-zone touches, pass-protection role and offensive-line availability.
- WR/TE: routes, route participation, target share, air yards, catchable targets, alignment, coverage, separation and explosive-play tail.
- First-quarter markets: opening-drive participation, first-drive scripts, first-quarter route/target/touch distributions and substitution patterns.

### NBA/WNBA
- Conditional minutes and rotation role, starter/bench status, usage, FGA, 3PA, rebound chances, potential assists, touches, matchup assignment and teammate-on/off effects.
- Separate expected opportunity from conversion efficiency.
- Account for blowout, foul, rotation and late-scratch scenarios.

### MLB
- Confirmed lineup slot, plate-appearance opportunity, handedness, starter/bullpen context, pitch-count/role, park/weather and market-specific event rates.
- Do not infer lineup or playing time before official confirmation.

### Opportunity stability
Summarize mean/median workload, standard deviation, coefficient of variation, role changes and source confidence. Do not convert workload into a sporting probability unless the controlling fitted specialist explicitly owns and certifies that feature path.

## 5. Matchup and personnel intelligence

- Verify official availability, starters/lineups and material personnel changes.
- Assess coverage/defensive tendencies, opponent personnel, venue, weather, rest/travel and game environment only where relevant to the market.
- Distinguish independent corroborating publishers from syndicated copies of one report.
- H2H is secondary, matchup-specific evidence only. Check QB/coordinator/coach, defensive personnel, player role and scheme continuity. Small samples must have little or no influence; unavailable H2H is not a blocker and must not be imputed as positive evidence.
- Record counterevidence and kill triggers, not just supporting factors.
- Evidence-only context must not become a manual probability haircut or model feature.

## 6. Availability and line-value intelligence

Reconcile official status, role changes, late scratches, lineup confirmation, exact current offer and all timestamped line snapshots.

Line movement must preserve opening and current line, each observation timestamp, exact provider/event/player/market/period/settlement identity, line change in the provider's native tick, and whether new injury/role information explains the movement.

Do not mix providers or market periods. Separate original line, current line, WOW exact-line projection and market evidence. A moved line is a different scoring input and requires fresh WOW scoring. PropsMadness and sportsbook prices never replace the PrizePicks offer.

If sportsbook quotes exist, calculate no-vig/CLV only from matched two-sided same-book quotes with exact identity. Market prices are market evidence, not WOW sporting probability.

## 7. Fitted probability and calibration

Every candidate direction goes through the canonical WOW scoring route and its controlling certified fitted specialist. Preserve the immutable pregame receipt, model/artifact identity, source snapshot, calibration version, model probability, calibrated probability, calibrated lower bound, publishability, rank eligibility and exact terminal result.

The research-priority score below is an ordering aid for research attention only. It is not a probability, may not overwrite the specialist, and may not admit a held/non-rank-eligible row.

### Research-priority weights (not trained model parameters)

| Component | Weight |
|---|---:|
| Controlling fitted calibrated lower bound | 25% |
| Opportunity stability | 20% |
| Distribution and exact-line value | 20% |
| Matchup intelligence | 15% |
| Availability/personnel certainty | 10% |
| Historical consistency | 5% |
| H2H evidence | 5% |

Convert the governed calibrated lower bound to a 0–100 component for this research-priority calculation. Other component scores must be evidence-backed 0–100 assessments with traceable source receipts. If H2H is unavailable or underpowered, omit it and renormalize the remaining weights; never manufacture an H2H score.

Candidate Intelligence 2.0 does not rank official candidates by this weighted score. Official rank remains controlled by the backend's calibrated lower bound and stricter specialist-specific rank contract. The research score may break ties or prioritize manual review only. Preserve the calibrated probability/lower bound byte-for-byte through overlays and portfolio optimization.

## 8. Portfolio optimization

- Construct slips only from the frozen, current, exact-line, governed candidate pool.
- Evaluate empirical dependence only from paired, same-time, same-event, same-market-definition settled histories with enough observations and official results. Report sample size and uncertainty. A descriptive correlation or historical co-hit rate is not itself a future joint probability.
- Scenario dependence requires a documented scenario set, calibrated scenario weights, conditional opportunity distributions and a validated joint outcome method. Missing or unvalidated inputs mean dependence unresolved.
- Never assume independence for unresolved same-event legs. Never invent a correlation coefficient, apply a narrative correlation haircut or multiply individual probabilities and label the result as governed joint probability.
- Use the existing V17 portfolio optimizer and its explicit dependence receipts. If dependence is unresolved, hold the multi-leg card or shrink it; do not downgrade any individual leg's sporting probability.
- Optimize against the actual PrizePicks payout structure and entry type. Calculate expected return only when exact current payout rules and a defensible joint distribution exist. Otherwise show structural qualification only and mark joint probability/EV unavailable.
- Do not force team balance or any other aesthetic balance. Four Detroit candidates may all be selected if they are the strongest independent and mathematically qualified candidates.
- Compare 2-, 3-, 4-, 5- and 6-leg structures where payout context permits. A larger slip is not inherently better. No filler legs.

## Postgame grading and learning

After official final settlement:
- link the original immutable pregame prediction to the exact official settlement identity;
- grade the original recommendation and actual platform entry separately;
- preserve exact original line, side, period, event/player identity, provider and settlement rule;
- distinguish WIN, LOSS, PUSH, VOID, DNP and postponed/canceled states;
- calculate Brier score and log loss only for valid binary WIN/LOSS outcomes with a frozen pregame calibrated probability;
- retain CLV, line movement, opportunity miss, role/news change, model miss, calibration error, data-quality error and portfolio-dependence error as separate failure categories;
- never use a final result to backfill pregame features or revise the frozen prediction;
- reuse the existing V17 postmortem/core-intelligence pipeline: postmortem_learning_ledger.py, learning_capture_guard.py and core_intelligence_runtime.capture_settled_prop_observations; do not create a parallel settlement ledger;
- append learning records; never mutate historical receipts;
- repeated slips containing the same underlying prediction are not independent training observations.

The existing learning capture is advisory-only and fail-closed: it requires frozen pregame timing, immutable lock, source snapshot, fitted artifact provenance, publishable calibrated probability, exact scalar line/direction settlement and official settlement source. PUSH/VOID/non-binary outcomes remain excluded from Brier/log-loss calibration. The existing cohort/hypothesis workflow is for review only; it does not automatically retrain or promote.

Learning records may inform a proposed future experiment. They cannot automatically retrain, tune, certify or promote a fitted model. Any production model change requires a separately versioned dataset, temporal holdout, calibration/certification replay, independent QA and protected release acceptance.

## Required output and status vocabulary

Show full-board acquisition/reconciliation counts; eligible, scored, held, rejected, unsupported and unreadable candidates by sport; official governed candidate ranking with exact line and calibrated lower bound; distribution and opportunity evidence with sample sizes; exact-line sensitivity and timestamped line movement; injury/role/matchup counterevidence and kill triggers; PM exact-offer verification separately from WOW model qualification; dependency status, payout context and whether joint probability/EV is actually available; immutable receipt IDs and final pregame refresh time.

Use MODEL_QUALIFIED, RESEARCH_ONLY, HELD, REJECTED, UNSUPPORTED and UNREADABLE precisely. Never call a descriptive hit rate a probability or a PM offer a WOW model pick.

## Safety and release invariants

- can_execute=false always.
- DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true.
- V17_TERMINAL_REDUCER remains the terminal authority.
- No market order, wager, account action or live execution.
- No automatic model training, fitting, calibration change, certification or promotion.
- Candidate Intelligence 2.0 remains research-only until exact-head tests, independent QA, Release Authority and protected acceptance pass.
