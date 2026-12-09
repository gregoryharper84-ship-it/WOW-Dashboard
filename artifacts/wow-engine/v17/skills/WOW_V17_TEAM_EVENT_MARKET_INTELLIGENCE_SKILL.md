# WOW V17 Team/Event Market Intelligence

status=V17_ACTIVE_INSTRUCTION_LAYER
probability_authority=GOVERNED_BACKEND_ONLY
controlling_route=LLP_TEAM_BETTING_ENGINE
terminal_authority=V17_TERMINAL_REDUCER
can_execute=false

## Purpose

Apply player-prop-grade research, exact-contract identity, freshness, evidence reconciliation, and postmortem discipline to team/event markets across every supported sport. This skill compiles intent and research requirements; it is not a probability model and cannot certify or score a market.

## Supported market families

| Market family | Exact contract identity | Required outcome representation |
|---|---|---|
| MONEYLINE / outright winner | sport, official event, outcome space, period, settlement | binary or multiclass; preserve draw, tie, no-contest and void outcomes where applicable |
| SPREAD / handicap | event, exact handicap, selected side, period, settlement | fitted margin distribution and push/partial settlement mass |
| GAME_TOTAL | event, exact total, OVER/UNDER, period, settlement | fitted combined-score distribution and push/void mass |
| TEAM_TOTAL | event, selected official team, exact total, OVER/UNDER, period, settlement | fitted selected-team score distribution and push/void mass |
| SEGMENT_MONEYLINE | event, exact period/segment, outcome space, settlement | segment-specific fitted outcome distribution |
| SEGMENT_SPREAD | event, exact period/segment, handicap, side, settlement | segment-specific margin distribution |
| SEGMENT_TOTAL | event, exact period/segment, total, OVER/UNDER, settlement | segment-specific score distribution and push/void mass |

PLAYER_PROP remains a separate market family controlled by WOW_PROP_LANE. Shared research standards do not authorize cross-lane scoring.

## Mandatory compiler output

Every candidate must preserve:

- canonical sport and official event identity;
- market family and exact market/offer identity;
- period/segment and exact line (null only for markets that have no line);
- selected side/direction, including OVER or UNDER for totals;
- selected team identity for TEAM_TOTAL;
- official settlement basis, including overtime, draw, tie, push, void, retirement, no-contest or dead-heat rules where relevant;
- forecast as-of cutoff, source observation times and freshness policy;
- exact controlling specialist, artifact and calibrator identity where available;
- source provenance, rights status, and immutable evidence/Action receipt identifiers.

Never guess a side, team, adjacent line, period, settlement or specialist. Alternate lines are separate contracts. A changed line, side, team, event, period, settlement, start/status or material input invalidates the relevant prior candidate/receipt and requires the route's final refresh.

## Research and feature checklist

Research relevant, timestamp-valid inputs for the sport and market: team/player availability, confirmed lineups/starters, role/workload, pace/volume, scoring efficiency, matchup, venue, rest/travel and weather where relevant. Features must have been available at the prediction cutoff. Distinguish opportunity from production and avoid double-counting inputs already consumed by the specialist.

Maintain separate market evidence: opening/current/closing lines and prices, source/book, quote timestamp, de-vig method, consensus dispersion and movement. Market evidence is a comparator or governed challenger feature only; never relabel implied probability as sporting probability.

For game/team totals and spreads, require a validated fitted distribution, not only a mean projection. Preserve exact-line push/void/partial settlement mass. For ML preserve binary/multiclass outcome semantics. Do not assume independent team scores or independent markets; dependence claims require validated joint-distribution evidence.

## Routing and typed outcomes

- MONEYLINE, SPREAD, GAME_TOTAL, TEAM_TOTAL and supported segment team/event markets route to LLP_TEAM_BETTING_ENGINE and exactly one sport/market fitted specialist.
- PLAYER_PROP routes to WOW_PROP_LANE and exactly one sport/stat fitted specialist.
- Market research, Scout, capper opinions, odds and generic reasoning never own numerical probability.
- Missing/unsupported specialist, input, source rights, market quote, settlement, calibration, lower bound, receipt or freshness remain distinct typed blockers. Do not convert market-data failure into model absence or vice versa.
- Every discovered candidate is reconciled exactly once to scored, typed blocked, unsupported, superseded or duplicate. Never silently drop rows.

## Evaluation and learning

Evaluate each exact sport × market × period × line cohort separately. Use event-grouped chronological train/calibration/holdout splits, prediction-time feature availability, embargoes and exact official settlement. Report n, distinct events, coverage/abstention, Brier/log loss or multiclass ranked probability score as appropriate, calibration slope/intercept, forecast-vs-actual, lower-bound reliability where required, uncertainty and counterexamples. Track CLV and market accuracy separately from sporting probability.

For every settled prediction, preserve the immutable pregame forecast and grade separately:
1. outcome;
2. fitted model and distribution quality;
3. calibration and lower-bound reliability;
4. input freshness/provenance;
5. market/CLV quality;
6. card construction and dependence.

Follow PRESERVE → DIAGNOSE → LEARN → PATCH ONLY WHEN EARNED → REGRESSION-CHECK. A win/loss alone does not prove model quality. No retrospective forecasts, post-event features, thin-sample weight changes or automatic promotion.

## Hard governance

V17_TERMINAL_REDUCER remains sole terminal authority. No skill, research receipt, market quote, PR, CI result or model candidate self-certifies. No production weight/calibrator/threshold change or promotion without governed evidence and acceptance. No wager/order execution. can_execute=false.
