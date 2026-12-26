# WOW V17 First-Half Prop Intelligence

status=RESEARCH_ONLY
probability_authority=CONTROLLING_SPECIALIST_ONLY
terminal_authority=V17_TERMINAL_REDUCER
can_execute=false

Run the integrated NFL first-half checks through v17.slip_research_preflight.audit_research_slips after exact-line canonicalization and before research-card ranking. Do not create a parallel scoring or probability path.

Require exact event/player/market identity, line, direction and 1H period; immutable pregame timestamp; exact current offer and timestamp; confirmed starting QB identity/status; player availability and current role; expected first-half exposure; first-half opportunity distribution; and game-script scenarios.

Passing markets require first-half pass-attempt and efficiency distributions plus protection/pressure scenarios. Receiving markets require route participation and QB-conditioned route/target/catch distributions; receiving yards additionally require yards-per-catch and explosive-tail evidence. Rushing markets require verified backfield role, carry scenarios, designed QB runs/scrambles where relevant, and workload reallocation evidence for material inactive teammates. Touchdown markets require first-half red-zone opportunity distributions. Unsupported stat families are typed HOLDs. Composite markets require a governed joint distribution.

Hard HOLD on live/started/final rows, postgame feature leakage, mismatched or stale identity/chronology, QB change without conditioned distribution, role change without conditioned distribution, inactive without workload reallocation evidence, missing exact offer, stale offer, unknown player status, or missing first-half distribution. Missing evidence is a blocker for a STRONG claim and a disclosed warning for provisional research, consistent with the existing optimizer contract. Material news observed after the first-half envelope requires a refreshed first-half scenario; negative or unordered quantiles are invalid.

Opportunity-first review must explicitly test stable/emerging/declining role trajectory, recent-versus-baseline targets/carries, teammate workload competition and reallocation, market-specific defensive scheme, exact current line freshness, and downside quantiles. Independent projections may be compared for disagreement but are contextual evidence only, never WOW probability. A small set of successful picks is a research hypothesis, not causal proof or calibration evidence. MORE and LESS must receive symmetric review; first-half distributions must be separately estimated and cannot be derived by scaling full-game averages.\n\nA comparable first-half sample below eight is a warning. L10 hit rate, matchup grade, sportsbook price, research score and evidence completeness are descriptive only and must never be converted into WOW probability.

Postgame outcomes belong in a separate settlement/retro dataset after exact event, period, market, player, line and official result reconciliation. Never backfill pregame receipts or leak postgame values into pregame scoring.

No fitted specialist, calibration, lower-bound, certification, publication, terminal or execution changes. Missing evidence remains typed HOLD. can_execute=false.
