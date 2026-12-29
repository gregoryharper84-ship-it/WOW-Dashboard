# WOW V17 Best Props Skill

skill_id=WOW_V17_BEST_PROPS
owner=WOW_BETTING_ENGINE
can_execute=false

## Trigger
Use for requests such as `best props today`, `best model props`, `full model props`, or the props portion of `Run V17 Daily Picks`.

## Objective
Find the strongest governed player/scalar props available today across all supported sports and supported market types. Do not silently collapse the search to one familiar market such as pitcher strikeouts.

## Workflow
1. Discover the current slate and candidate prop markets across supported sports.
2. Build a broad candidate pool before ranking. Include every supported prop family the available board/data exposes.
3. Invoke `WOW_V17_RESEARCH_MARKET_CONTEXT_SKILL.md` for material candidates to refresh event/player identity, lineup/role/injury/status, workload/opportunity, relevant recent + longer-run samples, opponent/matchup context, venue/weather/rest/travel where applicable, and current market context with source/as-of provenance.
4. When sufficient pregame role/opportunity/distribution evidence exists, apply `WOW_V17_JS_STYLE_INTELLIGENCE_SKILL.md` as an additive research annotation across the full candidate pool. JS archetypes/research priority may affect research order only; they may not remove non-JS rows, create probability, or alter specialist/calibration outputs.
5. Route each candidate to exactly one certified controlling prop specialist through WOW.
6. Where refreshed evidence is a certified fitted input, ensure it reaches the governed hydration/scoring path. Otherwise keep it evidence-only; never invent a second numeric penalty.
7. Require the route's valid numeric probability package. Where required, require calibrated probability and calibrated lower bound.
8. Preserve typed failures exactly. Do not replace an unavailable/failed fitted route with web projections, sportsbook odds, recent hit rate, or narrative probability.
9. Apply exact-vs-adjacent-line discipline. `EXACT_LINE` may support exact-line no-vig/economics; `ADJACENT_LINE` is context only; `NO_MARKET` means no suitable current comparable market.
10. Rank official supported candidates by calibrated lower bound, then calibrated probability as a tie-breaker unless a stricter route-specific contract controls.
11. Deep-review the highest-ranked rows for material contradictions and market disagreement without mutating the fitted probability unless the certified model actually consumes that input.
12. Return the best plays, not a quota.

## Required output
For each official pick show:
- rank
- sport and event
- player
- market/stat
- exact line
- MORE/LESS or route-specific side
- model probability
- calibrated probability
- calibrated lower bound
- terminal/model status
- controlling specialist
- market-evidence type: `EXACT_LINE`, `ADJACENT_LINE`, or `NO_MARKET`
- exact-line market/no-vig or movement context when available
- strongest supporting evidence
- material contradiction/risk
- evidence as-of/provenance summary when material

## Publication rules
- Official leaderboard: only governed fitted-model-supported rows with the numeric package required by that route.
- Research-interest rows may be shown separately but never blended into the official ranking.
- Unsupported exact lines, unsupported sports/stats, identity failures, or scorer failures remain fail-closed.
- Research/market evidence never substitutes for the fitted model.
- Never manufacture a probability to fill the board.
- `can_execute=false` always.


## PropsMadness V5 predictive interpretation — research only

PropsMadness remains a manually viewed discovery/context source. Its hit-rate badges, matchup grades, displayed averages, odds, and qualitative labels are not sporting probabilities and do not replace the controlling WOW V17 specialist.

### Full-board discovery and denominator discipline
- Discover the full available slate and all supported market families before restrictive filtering. Evaluate MORE and LESS independently; do not infer one side by reversing the other.
- Record the visible scope, date, platform, market families, row counts, pagination/access gaps, duplicate offers, and capture time. A filtered view is not a full-board scan.
- Do not set a pick, slip-leg, or category quota. PASS/HOLD is a valid outcome.
- Preserve filter provenance and row counts for baseline, role-adjusted, and matchup-adjusted views. Never present a post-filter hit rate without its retained sample size and the unfiltered baseline.

### Multi-window distribution and threshold resilience
- Review L5, L10, L15, L20, L30, and season where available. L20 may be computed from individually verified game logs when PM does not display it; identify the source and calculation.
- For each window report hits, eligible games, pushes/voids/missing games, raw game-by-game values, mean, median, dispersion, and signed clearance/miss distance from the exact current threshold.
- Separate outcome-vs-current-line frequencies from historical-line results. If historical lines are unavailable, do not imply historical market hit rates.
- Test alternate thresholds and show how the hit rate and distribution change. A narrow clearance is weaker evidence than a resilient distribution; an average alone can be distorted by outliers.
- Never rank L5-first. A short-window surge or decline requires a role, opportunity, or context explanation before it changes research priority.
- Apply explicit small-sample warnings. Filtered samples do not become stronger evidence merely because their percentage is higher.

### Opportunity-first, market-specific interpretation
- NBA points: minutes/role, usage/touches, FGA, FTA, shot quality and locations; distinguish volume from conversion.
- NBA rebounds: minutes, rebound chances, contested/available boards, opponent miss profile, lineup size and teammate rebound competition.
- NBA assists: minutes, potential assists, touch/time-of-possession, teammate shot conversion and lineup availability.
- NBA threes: minutes, 3PA, attempt locations/quality, defender/coverage and conversion. For LESS 0.5 or other low-count binary lines, explicitly model attempt probability and make probability; one make can defeat an otherwise strong under history.
- NBA composites: preserve component distributions and their dependence; do not infer PRA from separate marginal hit rates.
- NFL rushing: snaps, carry share, expected carries, line/box counts, blocking and game-script sensitivity.
- NFL receiving: routes/route participation, target share, target depth, catch probability, yards after catch and teammate target competition.
- NFL passing: dropbacks/attempts, pressure, protection, QB availability, pace and score-state sensitivity.
- NFL touchdowns: red-zone/goal-line opportunity and role, not recent touchdown frequency alone.
- For other sports/markets, identify the market-specific opportunity denominator and separate opportunity from conversion before ranking.

### Lineups & Impact, role changes, and teammate competition
- When visible in the normal PM interface, inspect Lineups & Impact and teammate on/off comparisons as research context. Record which players were toggled and the sample sizes; do not infer causality from small or confounded samples.
- Quantify or explicitly mark unavailable the expected minutes/usage/attempt/target/carry change, replacement role, and competition for the same statistical opportunity.
- Reconcile current starters, injuries, rotation, role stability, rest, travel, blowout and foul risk against the historical sample. A healthy tag alone does not establish stable opportunity.
- Do not promote an historical under when a material role expansion or teammate absence changes the opportunity distribution without a fresh analysis.

### Baseline, role-adjusted, and matchup-adjusted views
- Keep three distinct views: (1) unfiltered historical baseline, (2) role/personnel-adjusted sample, and (3) opponent/matchup-adjusted sample.
- For each view show its inclusion rule, excluded rows, sample size, and source/as-of timestamp. Do not merge the views into one synthetic hit rate.
- Matchup grades and defense-vs-position ranks are supporting context only. Explain the exact statistical pathway connecting the opponent tendency to the player's opportunity.
- Similar-player and head-to-head samples are secondary and must not override current role, broader distribution, or exact market evidence.

### Game-script and adverse-path review
- Identify plausible game scripts, each scenario's conditions, expected opportunity changes, opponent counterstrategy, and the candidate's failure path.
- If quantitative scenarios are supplied by a separately validated fitted model, ensure they are mutually exclusive/exhaustive and report conditional outcomes with provenance. Otherwise keep scenario analysis qualitative; never invent scenario weights or alter fitted probabilities.
- Stress-test blowout, close game, foul trouble, injury substitution, pace changes, rotation changes, and unexpected teammate availability where material.
- Game-script intelligence is contextual to the controlling fitted specialist, not a competing predictor.

### Exact market economics and slip controls
- Verify the exact platform, contract/offer, event, participant, market, period, threshold, side, settlement rules, quote timestamp, availability, bid/ask, liquidity and fees where relevant.
- Distinguish no-vig market probability from platform break-even probability after payout terms and fees. Adjacent lines are context, not exact-line value.
- Measure cross-leg dependence, shared-event and shared-thesis exposure, duplicate player/market thresholds, and common game-script failure paths. Do not multiply leg probabilities under an independence assumption unless clearly labeled as non-governed arithmetic.
- Keep probability, edge, price, liquidity, and portfolio suitability as separate decisions.

### Research-quality labels and authority
- Any proposed research-quality score or weighting is exploratory and unvalidated. It is not a probability, calibrated lower bound, model confidence, or authority to publish.
- PM green indicators, matchup grades, raw hit rates, public projections, sportsbook prices, and narrative cannot fill a missing fitted-model output.
- Official rankings require the controlling certified specialist's valid numeric package, required calibration/lower bound, immutable pregame receipt, and V17 terminal approval.
- Preserve typed holds and distinguish missing data, source access, identity, stale offer, scorer, model, calibration, and terminal failures.
- Use PropsMadness manually through its normal website interface. Do not scrape/parse its DOM, automate navigation or collection, call internal endpoints, or transmit proprietary PM content to a backend/shared dataset/commercial service absent written provider permission.

### Postmortem and learning
- Keep research candidates, recommendations, PASS/HOLD rows, submitted entries, and settled entries in separate ledgers. Never infer that a recommendation was submitted.
- Grade the exact pregame threshold and direction against an independently sourced official settlement; record actual value, signed clearance/miss distance, source, settlement timestamp, and any line/role changes.
- No actual payout or entry result without a submission receipt and payout record.
- Preserve immutable pregame evidence. A postmortem cannot rewrite the original recommendation, prediction, probability, line, or settlement.
- Deduplicate identical/correlated thresholds and do not count multiple lines from one player/game as independent observations.
- Classify misses as identity/data, stale line, role/opportunity, matchup/game script, model/distribution, correlation/portfolio, settlement, or ordinary variance. These are review hypotheses until independently supported.
- Do not fit/recalibrate from one-day narratives, unverified chat summaries, or retrospective information unavailable pregame.

### Validation before promotion
- Compare (A) historical hit-rate-only discovery, (B) multi-window distribution review, (C) full role/matchup/context research, and (D) PM-context plus the controlling fitted specialist.
- Use chronological, event-clustered holdouts. Report selection coverage, hit rate, Brier/calibration where valid probabilities exist, false-positive rate, uncertainty, and net economics only where contemporaneous executable quotes and fees exist.
- Test incremental value over baseline and market context. Do not promote proposed weights or thresholds from one slate or one-day postmortem.
- Research changes may alter inspection priority only unless an approved model change separately passes its own governance and validation.

text invariants: can_execute=false; terminal_authority=V17_TERMINAL_REDUCER; probability_authority=GOVERNED_BACKEND_ONLY.
