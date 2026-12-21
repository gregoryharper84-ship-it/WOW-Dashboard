# WOW V17 PrizePicks Board-to-Slips Skill

skill_id=WOW_V17_PRIZEPICKS_BOARD_TO_SLIPS
owner=WOW_BETTING_ENGINE
portfolio_owner=V17_SHARED_CORE
can_execute=false
terminal_authority=V17_TERMINAL_REDUCER
probability_authority=GOVERNED_BACKEND_ONLY

## Trigger
Use for requests such as:
- `Use Full Model on this PrizePicks board`
- `Score the entire attached PrizePicks board`
- `Give me the best PrizePicks props from this board`
- `Evaluate both sides and build a verified pool`
- `Build 2-3 leg slips from the verified pool`
- `Run PrizePicks board to slips`

When a PrizePicks board is attached and the user asks for `best picks`, `Full Model`, `highest hit probability`, or equivalent, prefer this skill unless the user clearly requests a narrower prop workflow.

## Objective
Run PrizePicks in two governed phases:

```text
PHASE 1 — VERIFIED POOL
full readable board -> exact-line canonical scoring -> bidirectional best-side evaluation -> governed ranking -> current-board verification

PHASE 2 — SLIP CONSTRUCTION
verified governed pool -> dependency/exposure review -> strongest 2-3 leg structures -> final refresh
```

Do not mix the two phases. Model selection happens before portfolio/slip construction. Phase 2 cannot rescue, invent, or alter a sporting probability.

## Default mode
`POOL_ONLY` is the default when the user supplies a board and asks for best picks. Do not build slips until the verified pool exists unless the user explicitly requests both phases in the same turn.

Use `BUILD_SLIPS` only when:
- the user explicitly asks to build slips/cards; or
- Phase 1 already produced a verified governed pool and the user asks to continue.

If both phases are requested together, complete Phase 1 first, freeze the verified pool, then run Phase 2 only from that pool.

# PHASE 1 — VERIFIED POOL

## 1. Daily preflight
For `Full Model`, `best picks`, or full-board requests, call the governed V17 Daily snapshot path first as required by the host contract. Daily discovery/preflight does not replace row-level scoring.

## 2. Extract the entire readable board
Before ranking or filtering:
- extract every readable PrizePicks player/scalar row;
- preserve sport, event/opponent when available, player, stat/market, exact line, supplied direction if any, platform, capture timestamp, and source page/screenshot;
- deduplicate only identical market identities;
- do not drop a row because it looks weak, unfamiliar, unsupported, or inconvenient.

Unreadable or ambiguous identity stays typed/held. Never guess a player, stat, line, event, or direction.

## 3. Pregame eligibility
This is a pregame workflow.
- Freeze event identity/start time before scoring.
- If the event has started, preserve `EVENT_ALREADY_STARTED` / exact backend terminal semantics and exclude the row from the verified pregame pool.
- Never create, reconstruct, or backfill a pregame probability after event start or settlement.
- Realized results are never evidence for a retroactive model choice.

## 4. Direction handling — binding
For each exact-line prop:

### Explicit side supplied
If the user/source selected `MORE` or `LESS`, score only that direction unless the user explicitly asks for a comparison.

### No side supplied / best-side request
If the exact line is known but no direction is selected:
1. create a canonical `MORE` candidate;
2. create a canonical `LESS` candidate;
3. do this expansion before `/score-pick-request`;
4. score both through the same certified route/artifact/calibrator;
5. never default to `MORE`;
6. never stop merely because direction was omitted;
7. never use `PROP_DIRECTION_UNRESOLVED` as the terminal blocker for a valid best-side exact-line request.

For MLB 1IP, preserve exact certified-line support. Unsupported lines remain OOD/rejected; do not interpolate to manufacture support. If both directions are expected for best-side comparison, a missing side makes the pair incomplete.

## 5. Canonical Action scoring
Use the canonical batch `/score-pick-request` bridge, with no more than 50 canonical rows per batch.

Every canonical direction row must reach exactly one governed outcome or one exact Action-layer failure.

Required semantics:
- Action not attempted -> `LIVE_GPT_ACTION_INVOCATION_BLOCKED`, `scoring_attempted=false`, backend model capability unknown.
- Action selected/called but transport/auth/schema fails before a backend row receipt -> preserve the exact Action failure such as `PROP_ACTION_TRANSPORT_FAILED:<error_type>`; do not relabel it `MODEL_SCORER_FAILED`.
- Backend row receipt says specialist/scorer was not invoked because acquisition/eligibility terminated first -> preserve that exact typed blocker, e.g. `EVENT_ALREADY_STARTED`; do not call it a scorer failure.
- Controlling scorer actually invoked and then throws/times out/returns no valid completion -> preserve `MODEL_SCORER_FAILED` or the exact typed scorer failure.
- Malformed probability package -> `MODEL_OUTPUT_INVALID`.
- Required owned inputs insufficient -> `MODEL_INPUTS_INSUFFICIENT`.
- Exact controlling fitted capability/artifact absent -> `MODEL_UNAVAILABLE`.

Host Action invocation and backend specialist scoring are separate facts. Never infer `specialist_scoring_attempted=true` merely because an Action call was made.

## 6. Evidence and research
For material candidates, invoke `WOW_V17_RESEARCH_MARKET_CONTEXT_SKILL.md` as needed.
- Research may refresh identity, role/status, starters/lineups, workload, opponent context, venue/weather/rest/travel and current market evidence.
- Only certified fitted inputs may change the numeric sporting model package.
- Evidence-only context never becomes a manual numeric penalty or probability.
- For MLB strikeouts, do not double-penalize opponent/contact context already consumed by certified `opponent_context`.
- Keep `EXACT_LINE`, `ADJACENT_LINE`, and `NO_MARKET` distinct.

### JS Style Intelligence overlay — additive only
When enough pregame role/opportunity/distribution evidence exists, annotate prop candidates with `WOW_V17_JS_STYLE_INTELLIGENCE_SKILL.md` after research hydration and before final presentation. The overlay may add JS archetypes, threshold/opportunity burden, research priority, and shared-game-thesis metadata. It must never narrow the Full Model row universe, replace canonical MORE/LESS scoring, or alter model probability, calibrated probability, calibrated lower bound, rank eligibility, or terminal status. Missing JS features do not block specialist scoring. Live/postgame values from screenshots are learning evidence only and cannot backfill pregame JS features.

## November 19 regression preflight — binding research and admission fence

Before calling a six-leg card, a prop, or an individual anchor **strong confidence**:

- Use the existing `v17.slip_research_preflight.audit_research_slips` path to detect missing or stale market/role/opportunity evidence. It is a **research HOLD**, not model certification; its caller-supplied inputs cannot self-certify provenance.
- Verify the exact **entered** threshold, direction, player, stat and event against both the latest platform offer and the immutable scored receipt. If a research target was LESS 7.5 and the app offers LESS 7, it is a **different line requiring fresh specialist scoring**; never treat it as the same pick or imply it kept its recent hit-rate performance.
- Record the PrizePicks projection type (STANDARD/GOBLIN/DEMON) for each leg and the fresh whole-lineup Flex/Power payout context. Never treat Goblin payout economics as standard or quote gross payout from a generic six-leg table.
- Require official-player identity, *confirmed* participation, position/role, and a pregame opportunity distribution with workload source and lineup-scenario provenance. For NBA, use conditional minutes, attempts, potential assists or rebound chances as appropriate; for NFL, routes/snaps/targets. A last-10 make/hit ratio is context, **not** the projected opportunity distribution or calibrated probability.
- For NFL receiving/rushing props, require current starting-QB identity and availability, QB-conditioned target/catch distributions, possession/turnover/protection/playing-time scenarios, and (for receiving yards) yards-per-catch plus explosive-tail evidence. Rushing requires a verified role; QB rushing separates designed runs, scrambles, pressure conversion, kneel settlement and weather. Missing or stale evidence is a research HOLD, not a narrative-based probability adjustment.
- Treat the V3 offline NFL prop producer as a research candidate, not Full Model certification: its current line-evaluation holdout uses pseudo_line_prior10g and its artifact is can_execute=false. For ordinary research cards, missing QB/opportunity/downside context is a non-blocking warning and the result remains provisional. If the user explicitly requests strong confidence, set the card/leg confidence_label to STRONG and require the full evidence envelope; missing or stale context must hold that strong-confidence claim.
- A player's unresolved probable/questionable status, unsubmitted official injury report, minutes/route uncertainty, changed starters/teammates, or materially late injury news must create a **typed HOLD and a required official recheck**. A DNP is not retrospectively graded as a prop miss. Changes in context require versioned pregame scoring by the controlling specialist; research cannot supply a numeric haircut.
- Keep projected margins, all game scripts and nonstandard provider tiers as scenario inputs/annotations only. Freeze provider and news timestamps **before** event start; never infer what was known at submission time from later final reports.
- A six-leg Flex may be researched at the user's request, but **never filled to quota** when six governed, exact-line, independently reviewed legs do not qualify. Without a certified joint model and exact payout context, do not claim six-leg win probability, positive EV or a strong-confidence slip.
- Grade immutable original recommendation and submitted platform entry **separately**. Preserve threshold changes, ties/pushes, DNP/repriced lineup rules, and independently official-final outcomes; in-progress screenshot totals are not final grades.
- Reuse the existing V17 append-only postmortem/core-intelligence pipeline (`learning_capture_guard.py` and `core_intelligence_runtime.capture_settled_prop_observations`); do not create a parallel ledger or automatically retrain/promote from postgame outcomes.

These gates supplement—not replace—canonical `/score-pick-request`, the specialist's opportunity and availability ledger, calibration/publication gates, the existing portfolio optimizer or the V17 terminal reducer. `can_execute=false` remains binding.

## 7. Probability qualification
A row is eligible for the official pool only when the backend returns the route-required governed numeric package and publication/rank gates pass.

Where required, capture:
- model probability;
- calibrated probability;
- calibrated lower bound;
- `probability_publishable`;
- `rank_eligible`;
- controlling specialist;
- exact terminal/model status and blockers.

Never relabel sportsbook implied probability, no-vig probability, projection, recent hit rate, narrative judgment, or generic reasoning as governed model probability.

## PropsMadness Candidate Intelligence 2.0 — default research overlay

When PropsMadness is used for NFL, NBA, WNBA or MLB candidate discovery, also follow WOW_V17_PROPSMADNESS_CANDIDATE_INTELLIGENCE_2_0_SKILL.md.

Binding changes:
- Full-board acquisition precedes all ranking. Never prune the board by L10, PM sort order, player popularity or team balance.
- Compare L5/L10/L15/Season distributions side by side, including median, variance, quantiles, exact-line hit counts and Wilson uncertainty. These are descriptive evidence, not fitted probabilities.
- Evaluate workload/role opportunity before production and use market-specific opportunity denominators.
- H2H is secondary; missing or small-sample H2H cannot promote a candidate.
- Capture exact-line history, current line, opening line, timestamps and provider identity. A changed line requires fresh WOW scoring.
- Research-priority weights are research-only; official candidate rank remains governed by calibrated lower bound and the controlling specialist contract.
- Use exact, empirical or validated scenario dependence receipts. Unresolved dependence holds or shrinks the multi-leg structure; it never mutates a leg's probability.
- Preserve actual payout rules; do not claim joint probability or EV without a defensible joint distribution and exact payout context.
- Grade only against exact official final settlement linked to the immutable pregame receipt. Learning is append-only and cannot automatically retrain or promote a model.

PropsMadness support is limited to NFL, NBA, WNBA and MLB. Do not imply PM support for other sports. This overlay does not narrow the underlying WOW Full Model acquisition/scoring universe.

## 8. Rank the official pool
Rank official supported candidates by governed calibrated lower bound where the route contract requires it, then calibrated probability as a tie-breaker unless a stricter specialist contract controls.

Do not force a quota. Unsupported/held/rejected rows stay in diagnostics, not in the official verified pool.

## 9. Current PrizePicks board refresh — mandatory
Before a candidate enters the verified pool:
- refresh the current PrizePicks board;
- verify the exact player/stat/line still exists;
- verify the selected direction is currently offered;
- verify the event remains pregame;
- preserve the refresh as-of timestamp.

A completed sporting probability may survive a market/offer failure when backend rules allow, but the row must not be presented as a current PrizePicks recommendation unless the exact line + chosen direction are verified current.

## 10. Write before display
For any governed recommendation displayed as current/qualified, preserve the immutable pregame receipt and use `recordWowRecommendations` when required by the host contract. Show the recommendation only when the exact row is display-authorized.

## Phase 1 output
Return two useful sections.

### Verified Governed Pool
For each admitted candidate show:
- rank;
- sport/event;
- player;
- stat/market;
- exact line;
- selected direction;
- model probability;
- calibrated probability;
- calibrated lower bound;
- terminal/model status;
- controlling specialist;
- current-board verification + as-of;
- primary supporting evidence;
- material contradiction/risk;
- source board/page when relevant.

### Full Board Reconciliation
Account for every extracted base row. For undirected rows, show the MORE and LESS terminal/package disposition or exact Action-layer failure, selected side if one qualified, and the final pool status/blocker.

Reconciliation must explain:
```text
base rows extracted
canonical direction rows created
Action rows attempted
backend receipts returned
qualified rows
held/rejected/purged/transport-failed rows
omitted rows = 0
```

Do not build slips in `POOL_ONLY` mode.

# PHASE 2 — SLIP CONSTRUCTION

## Preconditions
Use only the Phase 1 verified governed pool.

A leg must have:
- exact player/stat/line/direction identity;
- current pregame board verification;
- valid governed sporting probability package;
- required rank/publication eligibility;
- immutable pregame receipt when required.

If a leg goes live, changes line, disappears, or loses its selected direction before construction, remove it and rerank. Do not substitute an adjacent line.

## Construction objective
Build the strongest practical 2-3 leg PrizePicks slips/cards from the verified pool while preserving each leg's sporting probability exactly.

Prefer:
1. stronger calibrated lower bounds;
2. stronger calibrated probabilities;
3. structural independence;
4. cleaner evidence/refresh state;
5. lower duplicate-thesis/session exposure.

Never add filler merely to reach a requested leg count or number of slips.

## Joint hit probability discipline
Use a certified joint/card probability model if one exists for the exact structure.

If no certified joint model exists:
- for legs cleared as structurally independent, an independence-product estimate may be shown as `INDEPENDENCE_ASSUMPTION_ESTIMATE`, never as governed model probability;
- `independent_joint_estimate = product(calibrated_probability)`;
- `independent_lower_bound_estimate = product(calibrated_lower_bound)`;
- use the lower-bound estimate as the conservative card-ranking signal when appropriate;
- for unresolved same-event/dependent legs, do not fabricate a correlation coefficient or numeric joint probability.

An independence estimate is portfolio math, not a new sporting model package.

## Portfolio governance
Apply `WOW_V17_PICK_CORE_SKILL.md` and preserve:
- `DEPENDENCY_CORRELATION_STRUCTURE`;
- `SESSION_DIRECTIONAL_DUPLICATE_THESIS_EXPOSURE`;
- same-event dependence;
- repeated player/stat thesis exposure;
- duplicate underlying matchup thesis;
- weakest-leg elimination.

Duplicate thesis is a portfolio risk only. Never lower model probability, calibrated probability, or calibrated lower bound because the same thesis appears on multiple cards.

Replace a marginal common hinge with a superior independent candidate when available. If not, shrink the number of slips or legs.

## Final refresh
Immediately before final publication:
- re-check every leg's event remains pregame;
- verify exact line + direction are still on the current board;
- preserve fresh timestamps;
- require each displayed leg's existing governed receipt/display authorization.

If the refresh changes identity/line/direction, the old score cannot be reused; fresh scoring is required.

## Phase 2 output
### Strongest 2-3 Leg Slips
For each proposed slip show:
- legs with exact line + direction;
- each leg's calibrated probability and calibrated lower bound;
- card joint probability only when certified;
- otherwise labeled independence-assumption joint estimate for independent structures;
- dependency/exposure note;
- weakest leg;
- current-board verification timestamp;
- final card status: `QUALIFIED`, `HOLD`, or `SHRUNK`.

### Exposure Summary
Briefly identify repeated thesis exposure across proposed slips and explain any candidate excluded solely for structure/dependency reasons without downgrading its individual sporting probability.

## Default user-facing shorthand
When the user uploads a PrizePicks board and says `Use Full Model`, interpret the request as:

```text
Use Full Model on the entire attached PrizePicks board. Score every readable exact-line pregame prop through the canonical V17 Action path. For rows where I have not selected MORE or LESS, evaluate both directions and choose the stronger governed side. Rank only eligible results by calibrated lower bound. Show model probability, calibrated probability, calibrated lower bound, exact terminal status, and blocker for every candidate. Then refresh the current board, verify the selected direction and exact line are still offered, and give me the strongest independent pool. Do not build slips yet. Preserve can_execute=false.
```

When the user then says `build slips`, interpret it as:

```text
Using that verified pool, build the strongest 2-3 leg slips by card-level hit potential. Minimize duplicate-thesis and correlated exposure. Shrink the card rather than add marginal legs. Preserve every leg's governed probability unchanged and clearly label any independence-assumption joint estimate as non-governed portfolio math.
```

## Non-negotiable invariants
- Exactly one controlling specialist owns each sporting row.
- No sportsbook implied probability, projection, hit rate, or narrative becomes governed probability.
- No default MORE.
- No direction-omission blocker for valid best-side exact-line requests.
- No retroactive pregame scoring.
- No adjacent-line substitution.
- No transport failure mislabeled as model-scorer failure.
- No portfolio probability haircut applied to individual sporting probabilities.
- No filler legs.
- `can_execute=false` always.
- Never place, approve, route, modify, or cancel a wager/order.
