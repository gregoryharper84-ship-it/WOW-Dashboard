# WOW V17 Daily Picks Skill Pack

status=V17_ACTIVE_INSTRUCTION_LAYER
can_execute=false
terminal_authority=V17_TERMINAL_REDUCER
probability_authority=GOVERNED_BACKEND_ONLY

## Purpose
This skill pack turns the normal V17 workflow into reusable user-facing skills without adding a new model layer or changing any fitted probability. It covers autonomous best-prop discovery, screenshot/PDF/pasted-board extraction, PrizePicks board-to-verified-pool/slip construction, cross-sport ML winner/upset discovery, research/market context refresh, and final best-pick/core construction.

## Default invocation
Use any of these phrases:
- `Run V17 Daily Picks`
- `Run V17 Best Props`
- `Review these screenshots with V17`
- `Run PrizePicks Board to Slips`
- `Run V17 ML Winners`
- `Build the V17 Core`

If the user says only `Full model`, `V17`, `best picks today`, or equivalent in a betting context, prefer the Daily Picks orchestration unless the request clearly narrows to one lane. If the user supplies a PrizePicks board and asks for `Full Model`, `best picks`, `highest hit probability`, or equivalent, invoke `WOW_V17_PRIZEPICKS_BOARD_TO_SLIPS_SKILL.md` in `POOL_ONLY` mode unless slip/card construction is explicitly requested.

## Automatic research/context stage
Before final ranking, invoke `WOW_V17_RESEARCH_MARKET_CONTEXT_SKILL.md` for material candidates. Refresh current event identity, starters/lineups/rosters, injuries/status/team changes, role/workload, relevant history and matchup context, rest/travel, venue/weather where applicable, and current exact/adjacent market evidence. Research may hydrate certified model inputs and audit results but never substitutes for the fitted model or invents a probability.

For prop candidates with sufficient pregame role/opportunity/distribution evidence, run `WOW_V17_JS_STYLE_INTELLIGENCE_SKILL.md` as an additive research annotation. JS research priority may change research order only; it cannot remove non-JS rows from discovery, create model probability, modify calibration/lower bounds, or override typed blockers. Preserve same-event thesis clusters as dependency context for downstream construction rather than as a probability bonus.

## Orchestration
### Mode A — DAILY_DISCOVERY
1. Run broad discovery through `WOW_V17_BEST_PROPS_SKILL.md` and `WOW_V17_ML_WINNERS_SKILL.md`.
2. Run research/market-context refresh on material candidates before final ranking.
3. When requested or useful, pass qualified candidates to `WOW_V17_PICK_CORE_SKILL.md`.

### Mode B — SCREENSHOT_REVIEW
1. Run `WOW_V17_SCREENSHOT_REVIEW_SKILL.md` first.
2. Extract every visible betting row before any scoring/filtering.
3. Route props to WOW and team/event ML rows to LLP.
4. Refresh research/market context for material candidates.
5. Rank only governed supported rows.

### Mode C — HYBRID
When screenshots are provided and the user also wants the best slate-wide plays:
1. extract and score screenshots;
2. independently discover the broader supported slate;
3. refresh research/market context;
4. deduplicate identical market identities;
5. present screenshot-origin and autonomous-discovery origin separately;
6. build the final core from the combined governed pool.

### Mode D — CASH_PROFITABILITY
Use when the user asks for cash singles, a profitability plan, paid Game Winners, return/ROI optimization, or which governed candidates should actually enter a monetary workflow.

1. Produce the normal governed probability leaderboards first. Do not alter the sporting probabilities.
2. For every PrizePicks Game Winner candidate considered for cash use, retrieve the exact current gross multiplier and timestamp plus an exact fresh two-way/no-vig reference market.
3. Run `v17.game_winner_cash_single_gate.evaluate_game_winner_cash_single`.
4. Include only `cash_single_eligible=true` Game Winner rows in the cash/profitability pool.
5. A cash rejection does not remove the row from `Best ML Winners`; show the probability result separately when useful.
6. Run normal structure/exposure governance, final refresh, immutable pregame write, and V17 terminal reduction before publication.
7. Never substitute a lower-quality Game Winner merely to preserve a requested number of cash singles.

### Mode E — PRIZEPICKS_BOARD_TO_SLIPS
Use when a PrizePicks board/PDF/screenshots/pasted board is supplied and the user wants the strongest props, a verified pool, or slips/cards built from that board.

1. Invoke `WOW_V17_PRIZEPICKS_BOARD_TO_SLIPS_SKILL.md`.
2. Phase 1 is mandatory: extract every readable exact-line prop, expand undirected best-side rows into MORE + LESS before the canonical Action, score all canonical rows, preserve exact typed failures, rank only governed eligible rows, refresh the current board, and freeze the verified pool.
3. Default to `POOL_ONLY`; do not construct slips merely because the user asked for `best picks` or `Full Model`.
4. If slips/cards are explicitly requested, run Phase 2 only after Phase 1 completes. Use `WOW_V17_PICK_CORE_SKILL.md` for structure/exposure governance.
5. Preserve individual sporting probabilities exactly. Card-level independence estimates are portfolio math only and must never be relabeled governed sporting probability.
6. Shrink the card rather than add filler or unresolved dependent legs.

### Mode F — CROSS_SPORT_RESEARCH_SLIPS
Use when the user asks to combine provisional NBA/NHL/NFL/NCAAB/other-sport ML,
spread, game-total, or player-prop research into multiple slips.

1. Preserve all original selections and freeze a source/line/time receipt before
   any kickoff, including sport + official event, outcome/period/settlement,
   player/team ID for props, the exact offered quote (not hypothetical odds),
   timestamp, bookmaker and a strict quote-freshness policy.
- Treat the V3 offline NFL prop producer as a research candidate, not Full Model certification: its current line-evaluation holdout uses pseudo_line_prior10g and its artifact is can_execute=false. For ordinary research cards, missing QB/opportunity/downside context is a non-blocking warning and the result remains provisional. If the user explicitly requests strong confidence, set the card/leg confidence_label to STRONG and require the full evidence envelope; missing or stale context must hold that strong-confidence claim.
For an explicitly requested 2x, 3x or 5x gross return target, set `target_gross_payout_multiple` on the card. Never infer a whole-lineup payout by multiplying leg odds; unsupported, stale, mismatched or below-target quotes remain research HOLD.
- For NFL receiving/rushing props, require current starting-QB identity and availability, QB-conditioned target/catch distributions, possession/turnover/protection/playing-time scenarios, and (for receiving yards) yards-per-catch plus explosive-tail evidence. Rushing requires a verified role; QB rushing separates designed runs, scrambles, pressure conversion, kneel settlement and weather. Missing or stale evidence is a research HOLD, not a narrative-based probability adjustment.
2. Run the existing V17 \`slip_portfolio_optimizer.optimize_portfolio\` with
   \`research_preflight_enabled=True\` and an explicit
   \`research_as_of_utc\`; its \`v17.slip_research_preflight.audit_research_slips\`
   audits the **entire unshrunk portfolio first** and then existing
   duplicate-thesis/critical-hinge logic shrinks the cards. Do not replace a
   failed review with a fabricated confidence, odds or filler leg.
3. Game totals require timestamped pace/possessions, opponent-adjusted
   offense/defense, lineup, rest/travel and tail scenarios plus a separately
   identified fitted totals-distribution/calibration receipt. Without it label
   \`TOTAL_DISTRIBUTION_UNVERIFIED\`; do not lead a 'strong confidence' slip
   with a narrative-only total or derive a total probability from a moneyline.
4. Verify player event/roster/team and line before presenting a prop, and
   preserve the independent source and actual pregame material-news rescore
   receipt when changes occur. A discovery headline alone is not verification.
5. Repeated exact theses across slips are \`CROSS_SLIP_DUPLICATE_THESIS_EXPOSURE\`,
   including UConn +3.5-like repeats at the same event/market/line. Same-event
   dependencies and 4+ legs are \`RESEARCH_HOLD\` absent a separately validated
   joint model. Prefer smaller, independent 2–3-leg structures when evidenced;
   do not claim a 5-leg multiplier implies superior win probability.
6. The preflight **never** independently authenticates a supplied receipt, marks
   the model certified, supplies executable pricing, ranks governed probabilities,
   or submits a bet. Even a context-complete preflight is
   \`RESEARCH_CONTEXT_REVIEWABLE_UNCERTIFIED\` and the integrated optimizer
   explicitly reports \`HELD_RESEARCH_ONLY\`. Certified model/published-value
   use requires separate independent model/terminal/market authorization and
   exact-head QA. \`can_execute=false\` always.

## Mandatory NBA/NFL recommendation and postmortem controls — 2026-12-15

These controls apply to every user-facing research card, same-game parlay (SGP), moneyline shortlist, and postmortem. They reinforce existing V17 owners; they do not create a new predictor, probability authority, certification path, or writer.

### A. Pregame versus live eligibility
- Resolve the official event ID, event status, and kickoff/tip time in the requested timezone at the exact decision timestamp.
- A pregame recommendation is eligible only while the official event remains SCHEDULED/NOT_STARTED and the decision timestamp is strictly before kickoff. If the event is LIVE, IN_PROGRESS, FINAL, POSTPONED, or otherwise not pregame-eligible, do not reuse a pregame line or present a pregame card as actionable.
- A live recommendation requires a separately registered and certified live specialist, current live market quote, live evidence snapshot, and its own immutable receipt. If that route is unavailable, return a typed HOLD / LIVE_MODEL_UNAVAILABLE.
- Run the existing slip research preflight on the entire unshrunk proposal before presenting any research SGP. A preflight HOLD cannot be overridden by narrative confidence or a requested leg count.

### B. Exact market and probability-versus-price separation
- Every displayed line/price must bind to the exact sport, official event, market family, player/team, period, side, settlement basis, exact line, bookmaker/platform, quote source, quote timestamp, and price. Do not invent or approximate a line and describe it as available.
- Missing, stale, mismatched, post-kickoff, or unauthenticated quote evidence means MARKET_UNAVAILABLE / RESEARCH_HOLD for price and value claims. Preserve a separately completed sporting forecast where its own contract allows; do not silently substitute odds.
- Only a genuinely certified fitted probability and its governed calibrated lower bound may support a model-qualified/value comparison. Compute break-even from the exact captured price. Show sporting probability, market-implied break-even, and value disposition as separate fields.
- Sportsbook odds, public consensus, capper opinions, hit rates, recent form, or LLM estimates are not WOW/LLP probabilities. A directional winner can be correct and still be poor value; a price disagreement is a review signal, not permission to force a pick.
- For a PrizePicks or other platform SGP, require the exact current combined offer/payout receipt bound to the exact ordered legs. Never infer the combo payout by multiplying individual leg odds.

### C. NBA trade, debut, and role-transition discipline
- A trade, new-team assignment, injury return, starting-lineup change, coaching/rotation change, or material teammate absence is a material context event. Preserve its source and observed/available timestamps and require a new pregame rescore receipt that proves the controlling specialist consumed it.
- Mark a traded/new-team player as a role-transition regime until current-team role evidence supports a stable regime. Prior-team history may inform underlying skill, but it must not be treated as proof of the player's new minutes, usage, touches, shot share, assist chances, or rebound chances.
- Never promote one exceptional debut or one poor follow-up into a new baseline. Apply regression/shrinkage only through the existing fitted/challenger methodology; a one-game result is a counterexample/research observation, not a coefficient update.
- Evaluate team-level opportunity redistribution across all relevant players: minutes, possessions, field-goal attempts, usage, potential assists, rebound chances, and on/off or role cohorts. Do not assume a new scorer adds volume without reducing or reallocating another player's opportunities.
- Use the existing NBA role-regime/context challenger and exact-line specialist work. Thin or unverified new-role cohorts remain provisional/HOLD; no manual probability, calibration, lower-bound, or ranking adjustment.

### D. NFL moneyline and player-prop discipline
- NFL game-winner probabilities belong to the controlling LLP team/event specialist. NFL player/scalar props belong to the exact WOW prop specialist and exact stat/period/line route. Never transfer a moneyline probability or narrative into a player-prop probability.
- If the NFL specialist lacks a current certified package, calibrated lower bound, or immutable pregame receipt, label the selection PROVISIONAL / MODEL_UNAVAILABLE / HOLD. Do not convert a research rank, market favorite, or capper consensus into a Full Model pick.
- NFL player props require canonical player/event identity, current team and role, relevant QB/OL/availability/opportunity context, exact-line evidence, the canonical Action result, and immutable pregame prediction receipt. Missing evidence snapshots or Action receipts remain typed blockers; historical fitted assets alone do not qualify a current pick.
- When market and fitted-model directions disagree, preserve both as separate evidence. Do not force the market side, the model side, or a high-confidence label without the applicable certified probability and price gates.

### E. SGP dependence and card construction
- Treat same-event, same-player, component/composite (for example points plus PRA), shared-team, and shared-game-script legs as dependent until a validated joint model establishes otherwise.
- Do not multiply marginal leg probabilities or describe narrative correlation as a joint probability. Without an authenticated, validated joint-scenario artifact and exact combined payout quote, joint probability/EV remain null and the card remains RESEARCH_HOLD / HELD_RESEARCH_ONLY.
- Reuse the existing weakest-leg, duplicate-thesis, same-event, and cross-slip exposure controls. Replace a leg only with a strictly stronger independent eligible candidate; otherwise shrink the card. Never add filler to reach three, five, or six legs.
- Do not label an SGP ELITE, STRONG, or high-confidence when its joint probability is unavailable or its same-event dependence is unresolved.

### F. Postmortem and learning discipline
- Keep three ledgers distinct: (1) frozen model recommendation, (2) chat/research suggestion, and (3) verified user-submitted ticket/accepted payout. A chat suggestion is not a model receipt; a model receipt is not proof of a submitted entry.
- Freeze exact event, market, side, line, quote, model/artifact/calibrator identity, timestamp, and pregame source receipts before kickoff. Grade only the frozen pregame recommendation against independently verified official settlement. Never backfill a missing pick, line, price, or probability from the result.
- Report win/loss/push/void separately, plus signed margin-to-line and the existing margin class / fragile-win diagnostics when exact actuals and lines exist. Fragile-win margin is postsettlement descriptive evidence only; it is not a pregame feature, confidence haircut, or automatic challenger trigger.
- Separate model accuracy/calibration, market value/closing-line evidence, card construction/dependence, actual ticket settlement, and ordinary variance. Missing receipts or small samples must be reported as NOT_VERIFIED / NOT_YET_ESTIMABLE.
- A single game, debut, narrow win, or isolated loss may create a documented hypothesis and regression fixture; it cannot justify changing weights, calibration, lower bounds, qualification floors, or specialist status. Any probability-changing challenger must use chronological replay, counterexamples, untouched holdout/forward evidence, and governed promotion.

### G. Mandatory final-response labels
- Use CERTIFIED_FITTED only when the exact specialist, current inputs, calibration/lower bound, immutable receipt, and terminal publication evidence are verified.
- Otherwise use PROVISIONAL, RESEARCH_ONLY, MARKET_UNAVAILABLE, LIVE_MODEL_UNAVAILABLE, or a precise typed HOLD. Do not describe an incomplete card as a completed Full Model or validated edge.
- State the exact event/time and exact quote freshness for any actionable-looking card. If the event has started or a required quote/receipt is absent, say that no verified pregame card is available rather than presenting stale reference lines.

Governance remains unchanged: V17_TERMINAL_REDUCER is sole terminal authority; can_execute=false; no wager/order placement, automatic submission, production probability mutation, or model promotion.

## Explicit full-slate game-winner card (NFL/NBA/NHL)

When the user requests all NFL, NBA and NHL game winners rather than a shortlist or cash singles, discover and independently verify every official scheduled playable event and use the existing LLP team/event synthesis owner. Present exactly **one researched winner per playable event**. No discretionary PASS for weak evidence, conflicting sources or missing certified probability: deepen injury, QB/goalie, rotation, volatility, scenario and current market reconciliation. Keep qualitative uncertainty visible, without asserting certified Full Model provenance.

Add a concise game-script finding beside each full-game research winner: expected winning path, opponent's realistic upset path, and the named swing factors. Preserve a source/as-of time and do not substitute the outcome actually observed after kickoff. Absent or late game scripts raise research-quality warnings, not an automatic PASS; numeric script weights remain unavailable unless separately fitted and certified.

Run read-only v17.llp_research_winner_card.audit_research_winner_card as the research user-card coverage preflight. Report its board_complete separately from research_evidence_fully_reconciled and from qualified fitted-model coverage. An unverified slate or incomplete/late/duplicate selection is an actual incomplete result, never silently filled by the validator. Model/terminal HOLD is preserved. Keep upset watch, fitted probabilities, research winners and submitted NFL Pick'em entries separated. Never mutate the shared Sheet, wager or automatically submit an entry.

## Multi-sport winner media brief and scenario sensitivity

For explicit all-game NFL/NBA/NHL winner cards, accompany every selected research winner with linked pregame media headlines (publisher and publication time), a source-supported central storyline, an opposing/counter storyline and the team's plausible game-script paths. Require expected, adverse and stress cases with qualitative script sensitivity and swing factors. Use authentic researched URLs and time-aware source evidence; never make up headlines, news, reporter quotes or calibrated scenario odds. The validator retains all game picks with research-quality warnings when coverage is missing and cannot promote them into Full Model. Keep narrative claims, confirmed personnel facts and market movement as distinguishable evidence classes.

## Retrospective research winner-card discipline

When reviewing yesterday's NFL/NBA/NHL research-only preferred winner card, run the read-only `v17.llp_research_card_retro.audit_research_card` contract with authentic frozen pregame receipts, an independently verified official slate, and independent settled results. Report `PREFERRED` and `UPSET_WATCH` cohorts separately; show missing receipts/results as HELD, and do not show an overall headline accuracy when slate reconciliation fails.

The optional `build_llp_learning_report(..., research_card_picks=..., research_card_finals=...)` integration keeps those descriptive grades outside certified fitted-model Brier/log-loss and calibration. Every realized miss produces an unvalidated sport-specific review hypothesis (NFL QB/turnover, NBA availability/replacement/offensive volatility, NHL goalie/rest/travel/special-teams/late-game). No automatic probability edit, upset flip, model promotion, historical pick rewrite, or Pick'em sheet mutation is permitted. Independent forward replay must demonstrate an improvement before release.

## Universal V17 rules
- WOW_BETTING_ENGINE owns player/scalar/prop rows.
- LLP_TEAM_BETTING_ENGINE owns team/event winner, favorite, underdog, upset, match-winner, and fight-winner rows.
- Exactly one controlling specialist owns each row.
- Scout/Research may gather and reconcile evidence but never substitute for a fitted model.
- Rank official model leaderboards by governed calibrated lower bound where the route requires it.
- Never relabel sportsbook implied probability, consensus projections, hit rates, narrative, rankings, or generic reasoning as model probability.
- `MODEL_UNAVAILABLE` and other typed fail-closed results are diagnostic outputs, not invitations to invent a probability.
- Missing market price may block value/economics analysis but must not erase completed sporting probability when the backend contract preserves it.
- Keep `EXACT_LINE`, `ADJACENT_LINE`, and `NO_MARKET` separate.
- Material research evidence must carry source/as-of provenance and must not use future information unavailable at decision time.
- Probability-card admission is not cash/profitability admission.
- For PrizePicks Game Winner cash use, `cash_single_eligible=true` is mandatory. `rank_eligible=true` alone is insufficient.
- `can_execute=false` always. Never place or approve a wager.

## Standard final response
Present only useful sections; do not force empty sections.

### Best Model-Discovered Props
For each official row show rank, sport/event, player + market + line + direction, model probability, calibrated probability, calibrated lower bound, terminal/model status, controlling specialist, exact/adjacent/no-market context, strongest supporting factors, and material contradiction/risk.

### Best Screenshot-Extracted Props
Same fields, plus source screenshot/page and extraction confidence.

### PrizePicks Verified Governed Pool
Show when `PRIZEPICKS_BOARD_TO_SLIPS` is active. Include rank, exact player/stat/line/direction, model probability, calibrated probability, calibrated lower bound, terminal/model status, current-board verification/as-of, and material risk. Account for every extracted base row in reconciliation; undirected rows must expose the MORE/LESS dispositions or exact Action-layer failure.

### Strongest PrizePicks 2-3 Leg Slips
Show only when Phase 2 was explicitly requested and a verified pool exists. Preserve each leg's governed probability, identify dependency/duplicate-thesis exposure, and show card-level probability only when certified; otherwise label any structurally independent product calculation as a non-governed independence-assumption estimate.

### Best ML Winners
For each official row show team/competitor, opponent, calibrated probability, calibrated lower bound, status, controlling specialist, market context, and primary risks.

### Best Underdogs/Upsets
Keep separate from favorites/winners. Do not call a market underdog an upset pick unless the governed sporting probability supports that side.

### Cash-Qualified Game Winners
Show this section only in `CASH_PROFITABILITY` mode. For each row include exact PrizePicks multiplier, platform break-even probability, exact market no-vig probability, calibrated lower bound, lower-bound platform edge, active safety buffer, lower-bound edge after buffer, freshness, cash gate status, and terminal ceiling. Do not include rows with `cash_single_eligible=false` as cash opportunities.

### V17 Core
Return the strongest 3–5 independent plays, or fewer when fewer genuinely qualify. Never add filler to hit a quota.

## Diagnostic appendix
Unsupported or incomplete candidates may be summarized separately with exact typed statuses such as `MODEL_UNAVAILABLE`, `MODEL_INPUTS_INSUFFICIENT`, `MODEL_SCORER_FAILED`, `MODEL_OUTPUT_INVALID`, OOD/rejection, acquisition blockers, Action/transport failures, `REJECT_NO_EDGE`, or unresolved cash-promotion evidence. They must never be mixed into the official qualified cash pool.

## Ranked cross-sport winner lists and retrospective baseline (research-only)

When GH requests an across-sports top-N research winner list (including college football, college basketball or women's soccer), provide one selected winner for each chosen event and state that the ranked sample is not a complete official slate. Frozen pregame identity, side, time, independent research and opposing game scripts remain necessary. College basketball research should check opponent quality, half-court defense, shooting variance and neutral court; college football should check rush matchup, QB and turnovers; soccer should check starting XI/rotation, finishing variance and the **draw** as an explicit third outcome. Keep headlines and plausible narratives separate from verified factors; no post-result causal attribution.

For its postmortem, use the additive read-only `v17.llp_ranked_winner_retro.audit_ranked_winner_retro` for a separately verified ranked cohort. Snapshot the selected team as HOME/AWAY, unique pregame receipt, user-visible freeze, exact league event ID, and independently sourced official final. Match *the same-time* full-game two-way market favorite, or three-way **regulation** soccer favorite (HOME/DRAW/AWAY), with independently verified event-specific source/visibility receipts; a soccer draw is a lost pick for either team winner. When market evidence is missing, report baseline unavailable rather than inferring an edge. Present research correctness, market-favorite correctness and incremental correct as separate quantities; a single-day winning record or parity with market favorites is not fitted-model validation. Grade verified signed spreads separately from outright results and never infer a cover pick from a winner pick. Research causal stories remain hypotheses pending frozen out-of-time tests.

This additive ranked subset audit must not be used to claim complete NFL/NBA/NHL slate coverage, GH submitted-card success, calibrated V17 probabilities, model learning, or live editor/deploy sync. Existing official full-slate and fitted-model grading paths remain controlling, `V17_TERMINAL_REDUCER` remains sole terminal authority, and `can_execute=false`.


## V5 cross-sport retrospective and moneyline research interpretation

### Team/event moneyline research context — LLP remains controlling
- Route team/event moneyline rows only to the controlling LLP moneyline specialist. Player/scalar props remain owned by WOW_BETTING_ENGINE; never mix the two routes or derive a team probability from a prop model.
- Before ranking a team, reconcile L5/L10/L15/L20/L30/season performance with opponent strength and schedule; separate overall, home, away, and neutral-site context where relevant.
- Review opponent-adjusted offensive and defensive efficiency, pace/possessions, turnover and rebounding profiles, shot quality/variance, special situations, rest/travel, back-to-back status, and coaching/tactical matchup where reliable data exists.
- Verify starting lineups, material injuries, minutes restrictions, replacement quality, rotation depth, and teammate on/off impact. Quantify only through an approved fitted input; otherwise annotate as research context and preserve the base model output.
- Build plausible expected and adverse game scripts, opponent counterstrategies, and swing factors. Quantitative scenario probabilities/conditional win rates require a separately validated model; qualitative narratives must not be converted into numbers.
- Compare the exact two-sided market quote with no-vig market probability, then separately calculate platform break-even after contract payout terms, fees, spread and liquidity. Market consensus is a comparator, never a substitute for LLP probability.
- Record opening/current price and timestamped movement, source, event identity and freshness. Distinguish market movement from model movement; do not treat line movement as proof of predictive value.
- Preserve upset paths even for heavy favorites. Do not infer a lock from favorite status, streaks, head-to-head records, or external projection alone.
- Missing/contradictory event, lineup, market, or fitted-model evidence remains a typed hold; do not force one pick per event unless the controlling task contract explicitly requires a research-only slate card.

### Cross-sport postmortem evidence contract
- Reconcile the official scheduled slate, frozen pregame candidate/recommendation receipts, exact threshold/side, event and participant identity, and independent official settled outcomes before reporting accuracy.
- Distinguish RESEARCH_CANDIDATE, RECOMMENDED, PASS, HOLD, SUBMITTED, and SETTLED. A suggested slip is not an actual entry; no payout is claimed without submission and payout receipts.
- Grade each exact market threshold and direction against official results. Preserve actual statistic, signed clearance/miss distance, settlement source/time, pregame line and capture time, availability/role changes, and shared-event dependencies.
- Keep team ML, player props, submitted cards, and fitted-model predictions in separate cohorts. Deduplicate correlated player thresholds and repeated same-event theses before calculating rates or confidence intervals.
- If immutable pregame receipts or independent settlement evidence are missing, classify the row UNVERIFIABLE and exclude it from accuracy, calibration, training and model-update claims. Never reconstruct a pregame receipt from chat history or use postgame facts as pregame features.
- Retrospective classifications are advisory. No automatic probability, calibration, threshold, specialist or model-weight changes.
- Validate any proposed improvement through chronological, event-clustered out-of-sample replay against the unchanged baseline before considering a governed change.

