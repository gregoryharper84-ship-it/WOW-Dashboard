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


## PropsMadness V3.1 operating contract — Candidate Intelligence 2.0

PropsMadness is a discovery, offer-verification, and evidence layer. It is not a probability authority and does not replace the controlling WOW V17 specialist.

### Discovery and candidate construction
- Start with the broadest available slate and market inventory. Do not apply restrictive matchup, hit-rate, or "A+" filters before candidate discovery.
- Discover MORE and LESS symmetrically across every supported market. Do not infer LESS by simply reversing a weak MORE thesis.
- Preserve the full source-visible candidate universe and report coverage, unavailable pages, pagination limits, duplicate rows, and held markets. A filtered subset is never described as a full-board scan.
- Do not set a candidate quota. The final pool size is determined by evidence quality, not a target such as 20 picks or six slip legs.
- Record the exact discovery timestamp, source page, sport, event, player, stat, period, line, displayed side/price, and source freshness. Displayed sportsbook odds are context, never model probabilities.

### Multi-window distribution review
- Compare L5, L10, L15, and season distributions side by side; do not rank L10-first.
- For every material candidate, inspect game-by-game values, average, median, dispersion, hit/miss margin, sample size, and missing/void games.
- Treat hit rate as a discovery feature, never a probability estimate. A high hit rate with repeated near-threshold outcomes is not equivalent to a stable distribution with meaningful clearance.
- Compare historical observations to the exact current line. If historical lines are unavailable, explicitly say the history is outcome-vs-current-line context, not historical line-value evidence.

### Opportunity, role, and matchup validation
- NBA: verify expected minutes, starter/bench role, rotation security, usage, touches, rebound chances, potential assists, teammate availability, and blowout/foul risk.
- NFL: verify snap share, routes, route participation, target share, carries, red-zone role, quarterback/lineup changes, and game-script sensitivity.
- Across sports: verify current official injury/availability status, event identity, opponent-specific market matchup, pace/environment where relevant, rest/travel, and source as-of timestamps.
- Explain why the role/opportunity should persist into the upcoming event. A recent production gap alone is not a thesis.
- Treat matchup grades and positional defensive ranks as supporting context; validate that the weakness maps to the player's exact stat and role.

### Exact offer and line movement
- Before promotion, verify the exact PrizePicks player, event, market, period, line, and side against the live offer. Record capture time and availability.
- Keep sportsbook comparables separate from PrizePicks offers. Never substitute a sportsbook line or price for the exact PrizePicks offer.
- Record discovery line, scoring-time line, final pre-lock line, and closing line when available. Re-score whenever the exact line changes; invalidate stale or suspended offers.
- Classify market evidence as EXACT_LINE, ADJACENT_LINE, or NO_MARKET. Adjacent lines are context only and cannot establish exact-line value.
- Track closing-line value separately from prediction accuracy. CLV is a market-quality diagnostic, not proof of model calibration.

### Scoring, ranking, and slip construction
- Route each verified candidate to exactly one certified controlling specialist.
- No PM statistic, sportsbook price, public projection, or narrative can fill a missing fitted probability or calibrated lower bound.
- Research-interest rows stay outside the official leaderboard. Publish official rankings only when the route's complete numeric package and immutable pregame receipt exist.
- Rank eligible candidates by calibrated lower bound, using calibrated probability only as the route-permitted tie-breaker.
- Compare MORE and LESS independently. Do not force either direction.
- For slips, measure correlation and duplicate exposure across players, games, teams, markets, and shared game-script assumptions. Preserve optimizer dependence evidence and do not assume leg independence.
- Build the best supported card, not a quota. If only four candidates pass, report four; do not manufacture two additional legs.

### Freeze, settle, and learn
- Freeze an immutable pregame receipt containing exact offer identity, line, side, model/artifact/calibrator identity, model output, calibrated lower bound, source timestamps, and scoring timestamp.
- Grade only frozen pregame predictions against independent official settlement. Keep submitted-card results, research-candidate results, and fitted-model results in separate ledgers.
- Record the actual value, exact line, signed clearance/miss distance, official result, settlement source/time, line movement/CLV, role changes, injury surprises, minutes/snaps/opportunity, and correlation/duplicate exposure.
- Classify misses as data/identity, stale line, role/opportunity, matchup/game script, model/distribution, correlation/portfolio, settlement, or ordinary variance. Keep the classification advisory until supported by evidence.
- A postmortem does not rewrite the frozen prediction or official settlement. It may create an advisory trainer handoff only when the existing postmortem-to-trainer evidence contract is satisfied.
- Do not fit or recalibrate from narrative notes, PM hit rates, or unverified historical lines. Require authorized source data, exact identity, chronological pregame features, independent labels, and separate holdout evaluation.

### Mandatory daily output additions
Report: full-board coverage status; source/page gaps; exact PrizePicks verification status; candidate counts by MORE/LESS and market; multi-window distribution; role/opportunity evidence; line movement; fitted specialist/receipt/calibration status; correlation/duplicate exposure; official vs research-only rows; and all typed holds.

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


### Practical PropsMadness UI operating sequence
Use the live interface as a research workstation, not as a pre-ranked pick list. Confirm the current page, selected sport, slate date, market tab, and visible offer platform before interpreting any row. UI labels and available controls can vary by sport and release; use only controls actually present.

1. **Explore broadly first.** Select the target slate/date, enable active offers when the task is specifically PrizePicks, and begin with all available markets. Capture the initial visible row count and any page/pagination limits. Do not begin with A+ grades, narrow hit-rate thresholds, or a single-stat tab.
2. **Narrow in stages, preserving counts.** Apply sport/date and offer availability first, then market family, then role/opportunity filters, then matchup/context filters. Record how many rows each stage removes and why. A filtered view is a research subset, not proof that the full board was scanned.
3. **Use Player Breakdown on shortlisted rows.** Open the player-level view and inspect the actual game log and distribution, not just the summary hit-rate badge. Compare L5/L10/L15/Season against the exact current line; note minutes/snaps, role, median, spread, clearance margin, and unusual games. Return to the broad pool if the breakdown exposes a new market or relevant candidate.
4. **NBA workflow.** Check expected minutes and rotation/starter status first; then teammate availability and role changes; then usage/touches and the opportunity measure relevant to the market (rebound chances for rebounds, potential assists for assists, shot volume/locations for points and threes). Use play-type, shot-zone, and matchup tools only when they explain the exact stat pathway. Treat 28+ expected minutes as a useful priority filter, not a hard eligibility cutoff; retain lower-minute players when role and opportunity are demonstrably stable.
5. **NFL workflow.** Match the metric to the opportunity: snap share and route participation before receiving props; target share and route role for receptions/receiving yards; carries, rushing share and game-script exposure for rushing; dropbacks/pass attempts and quarterback status for passing; red-zone usage for touchdown-related research. Use opponent/play-type and weather context only when relevant to the exact market.
6. **Use Odds Badge last.** Compare the exact market and settlement where a comparable sportsbook line exists. Label exact-line, adjacent-line, or unavailable comparison. Do not use the badge to choose a sporting probability or override the WOW fitted result.
7. **Refresh before handoff.** Re-open the exact PrizePicks offer and verify player, event, stat, period, line, direction, availability, and capture time. If the offer moved, disappeared, or the event started, invalidate the old candidate evidence and refresh or hold it.

**Filter discipline:** filters prioritize inspection; they do not certify a candidate. Do not hard-exclude a row solely because it misses a preferred minutes, matchup-grade, or recent-hit-rate threshold. Widen a thin candidate pool before relaxing evidence quality: inspect stable lower-minute roles and broader defensive ranks, while preserving the original filter settings and counts in the audit.

**Operator output:** report the Explore scope and coverage, filters actually used, Player Breakdown evidence inspected, rows retained/removed at each stage, exact offers refreshed, and rows not accessible. Never claim a control was used unless it was visible and actually applied.


### PropsMadness source-use boundary
- Use PropsMadness manually through its normal website interface unless the provider grants written permission for a specific automated integration.
- Do not use this skill or the Chrome extension to scrape/parse the PropsMadness DOM, automate site navigation or collection, call internal endpoints/APIs, or systematically copy/export its content.
- Do not send PropsMadness proprietary statistics, odds, rankings, charts, or other site data into a backend, shared dataset, commercial service, or third party absent the provider's written permission and a documented permitted scope.
- The extension may display WOW-originated candidates and let the user open PropsMadness manually. It must not inject scripts into PropsMadness pages, read page content, capture charts/rows, or transmit PM data.
- Where PM information is viewed manually, keep it as personal, non-distributed research notes within the limits of the provider's current terms. If permission is unclear, omit PM-derived data and use independently authorized sources instead.
- Recheck the provider's current terms before each material integration change; terms may change. A public API is not available according to the provider's help center.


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
- NFL touchdowns: red-zone opportunity and goal-line role, not recent touchdown frequency alone.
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

## PropsMadness operational hardening — injury regimes, LESS quality, identity, and card discipline

These controls make the existing V3.1/V5 research workflow explicit. They are discovery and process safeguards only; they do not create sporting probabilities, alter fitted features, calibrate outputs, or override V17.

### 1. Lock the exact event before interpreting a board row
- Start from the complete current-date slate in the user's timezone. Record the official event ID, event start/status, opponent, and the exact PropsMadness page/offer identity.
- When the PropsMadness URL or UI exposes a `match=` identifier, capture that exact value and verify its mapping to the official event. A remembered matchup, player roster, or similar-looking game is not an identity match.
- Recheck the exact player, market/stat, period, line, direction, platform, and current offer immediately before scoring/handoff. If the official event ID and PM match identity cannot be reconciled, or the event has started, HOLD/PURGE with the exact reason.
- Do not begin from a narrow three-game or Matchup-sorted slice unless the user explicitly limits scope. Discover the full eligible slate and market inventory first; record visible totals, filters, pagination/access gaps, and retained/removed counts. A partial view must be labeled partial.

### 2. Treat material teammate absences as a new opportunity regime
- Before evaluating either MORE or LESS, verify current official injury/availability reports for the player and material teammates. Preserve each status (`OUT`, `QUESTIONABLE`, `AVAILABLE`, etc.), source, and as-of timestamp.
- Explicitly identify whether absences change the player's minutes, starter/bench role, usage, touches, attempts, rebound chances, potential assists, routes, targets, carries, or other market-specific opportunities.
- Do not apply a normal-rotation historical baseline unchanged when key teammates are OUT or materially questionable. Separate comparable games with similar roster/role conditions where evidence permits; otherwise label the baseline as regime-mismatched and lower research priority or HOLD.
- A QUESTIONABLE teammate is not silently treated as either active or absent. If the uncertainty materially changes the thesis and cannot be resolved before lock, retain conditional research scenarios or HOLD; do not publish an unconditional high-confidence conclusion.
- Re-evaluate both directions: an absence can strengthen MORE through added opportunity and simultaneously invalidate a LESS thesis based on the player's normal workload.

### 3. Require opportunity suppression—not cold shooting—for a LESS thesis
- For every LESS candidate, state the mechanism expected to suppress the exact statistic: reduced minutes/role, lower usage, fewer attempts/chances, reduced routes/targets/carries, matchup-driven opportunity loss, or another market-specific mechanism.
- For three-pointers, separate attempts (3PA) from makes/conversion. A cold shooting streak with stable or rising 3PA is not, by itself, evidence for LESS. Require credible evidence of reduced attempt volume, minutes, role, or another causal opportunity constraint.
- Apply the same distinction to other markets: separate volume/opportunity from conversion/efficiency. Recent misses, low hit rates, or a short cold streak cannot substitute for an opportunity-based explanation.
- If the expected opportunity mechanism is absent, contradicted, or not verified, do not promote the LESS candidate. Keep it as research-only or HOLD.

### 4. Stress both directions against blowout and rotation tails
- For each material candidate, assess at least the competitive-game and blowout/uneven-rotation paths when the matchup and roster make them plausible.
- For MORE, test whether an early starter exit, reduced fourth-quarter minutes, foul trouble, or shortened rotation can remove the required opportunity.
- For LESS, test whether garbage-time or replacement minutes, depleted rotations, or opponent-extension can create extra bench opportunity and defeat the under.
- Record the pregame evidence supporting each path. Do not invent scenario weights or turn narrative game scripts into probabilities. If a material path is not represented in the fitted specialist, keep it as an explicit research risk rather than applying a manual probability penalty.

### 5. Build smaller cards; never fill a quota
- Default to a maximum of 2–3 legs in a recommended PropsMadness research card. This is a construction guardrail, not a requirement to produce three legs.
- A user-requested larger card is a target only. Do not add weaker legs to reach six; shrink the card or return `HOLD / NO_SLIP` when the remaining candidates do not independently qualify.
- Before card construction, deduplicate exact canonical theses and audit shared player, team, event, lineup, injury, and game-script dependencies across all cards. Repeated copies of one thesis are one model observation plus additional exposure, not independent evidence.
- Prefer distinct events where quality is otherwise comparable, but do not claim independence merely because players or games differ. Preserve the optimizer's dependence evidence; never multiply marginal probabilities as if legs were independent without a valid dependence method.

### 6. Keep V17 authority and publication labels strict
- If the exact controlling V17 specialist, required inputs, calibration, immutable pregame receipt, or terminal reducer is blocked, continue only permitted research and label every affected candidate `RESEARCH_ONLY / PROVISIONAL` or the exact typed HOLD.
- A PM hit rate, recent sample, external projection, market price, or assistant narrative cannot become a high-confidence pick or replace a missing fitted probability/lower bound.
- Preserve the backend-native failure: do not collapse missing inputs, unsupported routes, scorer failures, invalid outputs, or blocked Action invocation into a generic model-unavailable label.
- The controlling specialist owns the numerical probability; `V17_TERMINAL_REDUCER` owns terminal disposition; `can_execute=false` remains invariant.

### Required audit fields for these controls
For each candidate retain: official event ID; exact PM `match=` value and verified mapping status; event/offer capture timestamps; player and material teammate statuses with source/as-of; role/opportunity regime; market-specific volume versus conversion evidence; MORE/LESS thesis mechanism; competitive and blowout failure paths; same-event/shared-assumption links; V17 specialist/receipt/calibration/terminal status; and final disposition. Missing evidence remains explicit and cannot be inferred from memory.

