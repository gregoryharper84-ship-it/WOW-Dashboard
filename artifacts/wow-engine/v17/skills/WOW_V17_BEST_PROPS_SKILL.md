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
