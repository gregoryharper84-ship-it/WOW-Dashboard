# Elite-Plus NBA Player DNA — Historical Validation Contract

Status: implementation contract / research-only
Parent: WOW-Dashboard issue #2922
Design source: approved Elite-Plus selector design (2026-12-21)
PR: #3339

## Decision and scope

Historical validation comes before expansion. The founding universe remains the original 21 players, not 60:

- Scoring / high-usage guards and wings: Shai Gilgeous-Alexander, Luka Dončić, Jalen Brunson, Devin Booker, Anthony Edwards, Donovan Mitchell, Jayson Tatum.
- Playmakers / combo guards: Trae Young, Tyrese Maxey, Cade Cunningham, LaMelo Ball, James Harden, Nikola Jokić, Josh Giddey.
- Bigs / rebounders: Victor Wembanyama, Giannis Antetokounmpo, Domantas Sabonis, Rudy Gobert, Nikola Vučević, Ivica Zubac, Evan Mobley.

The first deep replay cohort is the nine recurring NBA players in the 18-slip public review: Luka Dončić (5 visible slips), Giannis Antetokounmpo (3), Victor Wembanyama (3), Shai Gilgeous-Alexander (2), Jalen Brunson (2), Tyrese Maxey (2), LaMelo Ball (1), Trae Young (1), Cade Cunningham (1). These are selection-frequency counts, not wins or probabilities.

No 60-player expansion until the nine-player replay and source coverage audit are complete.

## Mandatory evidence separation

Maintain three non-combinable datasets:

1. ACTUAL_SUBMITTED: exact original entry/position receipt proving the selection was submitted, with pre-event timestamp, exact contract, price/cost, payout terms, and immutable receipt hash. Only this class may establish Elite's actual submitted performance or ROI.
2. PROPSMADNESS_RESEARCH: candidate/line/history snapshots. These measure research context only and never count as Elite selections or submissions.
3. RETROSPECTIVE: recreated or hindsight selections that were not submitted. These may support counterfactual research only and never count as actual performance.

Additional source labels:
- PUBLIC_WINNERS_ONLY: visible winning receipts without the complete consecutive submission denominator. Preserve for source-behavior study; exclude from actual hit rate, ROI, model training, and source-reliability scoring.
- UNVERIFIED_POST_OR_RECAP: result claims or commentary without the exact original submitted contract and receipt. Do not grade as a submitted pick.
- MISSING / UNRESOLVED: retain explicit coverage states; never silently omit losses, pushes, voids, DNPs, or unsettled positions.

The existing immutable ledger at `artifacts/wow-engine/v17/experiments/elite_source_cohort/pick_ledger.py` is the canonical capture/grading foundation. Reuse it; do not create a second ledger. Its `WINNERS_ONLY` class is not sufficient by itself to prove a submission. Before counting a row as ACTUAL_SUBMITTED, require a separate auditable submission-proof reference bound to the original receipt hash. Extend the existing schema/API only if necessary, with append-only semantics and migration-safe tests.

## Historical evidence currently known (not a completed audit)

- Nov 14–28: 18 distinct visible public winning receipts; winner-biased.
- Nov 24–Dec 20: 40 reported Discord settled slips / 30–10 claim; at least three later losses were missing. This cohort is separate from the 18-receipt review and must not be pooled with it.
- Dec 14–23: additional public profile examples and posts, including a reported 0–3 NFL day on Dec 19.
- Oct 24–Nov 13: no complete consecutive, timestamped Elite pick-and-result ledger established.
- The 18-slip review showed 17 two-leg combinations, six same-player combinations and a typical multiplier near 1.96x. These describe the visible sample only; they do not establish combination win rate or profitability.
- The reported 30–10, the 18 visible wins, and any retrospective milestone replay are not model-training targets.

## Historical milestone hypotheses to replay

Use the exact historical milestone contracts, not the current PropsMadness line:

| Player | Elite milestone | Current research hypothesis |
|---|---|---|
| Shai Gilgeous-Alexander | 30+ points | scoring |
| Luka Dončić | 30+ points | points, assists, threes |
| Victor Wembanyama | 10+ rebounds | rebounds, points+rebounds, PRA, double-double |
| Giannis Antetokounmpo | 10+ rebounds (also 12+ in one receipt) | rebounds vs points |
| Jalen Brunson | 25+ points (also 35+ PRA in one receipt) | points vs rebounds+assists/PRA |
| Trae Young | 6+ assists | assists vs first-quarter assists and rebounds+assists |
| Tyrese Maxey | 4+ assists | assists |
| LaMelo Ball | 4+ assists | assists |
| Cade Cunningham | 35+ PRA | PRA and component markets |

These are hypotheses and thresholds extracted from historical reports, not claims of exact line-matched grading. Preserve each actual receipt's exact contract, period, side, platform and settlement rule. Do not substitute a current sportsbook/PropsMadness line.

## Replay design

A. Submission reconstruction
- Deduplicate by immutable original receipt / platform position identity, not by recap text.
- Capture original submission time, event start, platform, exact player/event/stat/threshold/direction/period, price, fee, cost, max payout and settlement semantics.
- A capture at or after event start is LIVE, not pregame.
- Reconcile the full source window, including losses and missing records. A winning-only sample is never the denominator.

B. Official outcome reconstruction
- Use the existing official NBA history and context-history adapters; bind exact NBA player ID, official event ID, event start, final status, official stat value, and source receipt.
- Preserve games played separately from DNP/inactive/void/unresolved cases.
- Compute each historical milestone with the actual contract operator. For an integer milestone “30+”, success is actual value >= 30; a push is only assigned when the actual platform contract specifies one.
- Do not use cached season totals or rolling hit rates as a substitute for dated game rows.
- Reconcile conflicting StatMuse/cache counts against official event-by-event records. The previously reported SGA 17/28 versus 18/28 conflict remains unresolved until the dated rows reconcile.

C. Player-market fingerprints
- For each of the nine players, replay points, rebounds, assists, threes, PRA, points+rebounds, rebounds+assists, double-double and other supported markets where exact official box-score components exist.
- Evaluate all available integer/half-point thresholds and MORE/LESS directions from the same dated distribution.
- Report L5/L10/L15/L30/season only when the exact date-bounded game rows exist; include n, mean, median, dispersion, hit count, DNP/missing coverage, and confidence intervals.
- Split by minutes/role and teammate availability only when those historical features are timestamped and recoverable. Missing role data is not zero.
- Compare Elite's chosen milestone with adjacent thresholds and the same player's other markets. This is retrospective description, not a prospective probability.

D. Two-leg combination analysis
- Reconstruct actual slips only from ACTUAL_SUBMITTED records.
- For every two-leg pair, retain whether legs are same-player, same-game, shared production driver, or unrelated.
- Compute observed joint hit frequency only from complete submitted-slip outcomes; preserve unresolved and void states.
- Compare with the independent product only as a diagnostic, never as the true joint probability.
- Model P(A and B) using conditional/joint historical outcomes and shared minutes, usage, game script, teammate availability and failure scenarios.
- A winners-only receipt sample cannot establish combination advantage. A higher raw hit rate is not profitability; exact net returns, fees and settlement terms are required.

## Acceptance and output

- Publish separate counts for actual submitted, public winners-only, unverified recap, PropsMadness research, retrospective and missing/unresolved records.
- Report exact coverage by source and date window before any hit-rate table.
- Report player/market milestone counts with denominator and missing-game coverage.
- Report two-leg joint results only for complete actual submitted slips, plus payout/fee-based ROI only where full transaction evidence exists.
- Keep the existing Elite-Plus thresholds: each calibrated lower bound >=65%; joint lower bound exceeds all-in break-even by >=4 percentage points; minimum 100 graded forward paper-trading plays before first performance review. These are future qualification rules, not retroactive evidence.
- Keep zero-play eligibility and maximum two selections.
- No automatic promotion, no model-weight changes, no live trading/orders, no new paid data, no production settings changes. Preserve `can_execute=false` and `V17_TERMINAL_REDUCER`.

## Build sequence

1. Reuse and independently inspect the existing Elite immutable ledger and NBA official-history adapters.
2. Add explicit submission-proof classification to the existing ledger if the current schema cannot distinguish a submitted position from a public winning receipt.
3. Import only rights-approved minimized receipts; do not store private Discord message text, usernames, attachment URLs, or raw private content in GitHub.
4. Reconcile official game logs for the nine-player cohort and publish a frozen line-matched replay packet with source hashes.
5. Build the player-market fingerprint and joint-slip analysis from those frozen rows.
6. Expand the 21-player founding universe only after the nine-player validation and coverage audit pass.
7. Run chronological forward paper trading and independent review.

Research-only. Documentation and offline tests do not establish that historical source records have been acquired, rights-cleared, loaded, independently settled, or performance-validated.
