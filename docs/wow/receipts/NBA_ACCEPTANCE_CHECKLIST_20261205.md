# NBA production acceptance checklist — 2026-12-05

`can_execute=false`. This is not `production_verified`.

## Live runtime

| Gate | Evidence | Status |
|------|----------|--------|
| Serving SHA | `84c42ec170984d2365e15266468e11625a18f39f` on `wow-governed-probability-engine` + worker | PASS |
| `WOW_V17_ACTIVE` | production env | PASS |
| ESPN scoreboard auth | `WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED=true` (web+worker) | PASS |
| ESPN personnel auth | `WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED=true` (web+worker) | PASS |
| Dry-run / no execution | every receipt `can_execute=false` | PASS |

## Authenticated Action score (producer-bound)

| Gate | Evidence | Status |
|------|----------|--------|
| Auth path | Render cron `crn-dc9oeiuk1f9s73fjgkr0` Bearer `WOW_ACTION_API_KEY` via `fromService` | PASS |
| Route | `POST /score-team-event-request` HTTP 200 | PASS |
| Caller | `wow_action_invocation_receipts`: `caller_class=ACTION_API_KEY` | PASS |
| Event | `NBA:espn-401909452` BOS@DET tip `2026-12-06T00:30:00Z`; teams `espn-8`/`espn-2` | PASS |
| Canonical hydration | Prior hold `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` cleared once ESPN numeric team ids were supplied | PASS |
| Terminal (latest) | `HELD` / `MODEL_INPUTS_INSUFFICIENT` / **`NBA_STARTING_ROTATION_NOT_CONFIRMED`** | HELD (typed, expected pregame) |
| Publication | `probability_publishable=false` | PASS (fail-closed) |

Latest cron run: `crn-dc9oeiuk1f9s73fjgkr0-1796444964`. Receipts: `nba-acceptance-dryrun-20261205.json`.

### Root cause note (abbreviation path)

Action rows that send tricodes (`DET`/`BOS`) failed identity resolve against SportsDataverse `home_id`/`away_id`, which masked as canonical hydration unavailable. Fix ready on `cursor/nba-hydration-alias-resolve-8df9` (abbreviation/display-name match + producer fault codes). Needs PR into `main` (branch protection). Dry-run used ESPN numeric ids to prove live hydration without waiting on that merge.

## Certification replay (frozen Nov 24 pair)

| Gate | Evidence | Status |
|------|----------|--------|
| Pair | `NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z` + `NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z` | PASS |
| Numerical replay | `numerical_replay_status=PASS` | PASS |
| Bundle | `exact_bundle_match=false`; `REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE` | HOLD |
| Bundle blockers | `CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE`, `SOURCE_PROVENANCE_NOT_CERTIFIED` | HOLD |
| Cert row | NBA still `SHADOW` / `CERTIFICATION_REPLAY_REQUIRED` | HOLD |
| Auto cert / promo | both false | PASS (inert) |

## Explicitly not claimed

- `production_verified`
- certification active / promotion
- publishable NBA team-event probability
- confirmed starting rotation / injury currency for BOS@DET

## Next gates

1. Merge `cursor/nba-hydration-alias-resolve-8df9` so Action hosts sending DET/BOS tricodes hydrate the same way.
2. Pregame personnel/lineup confirmation for a tip (or deeper personnel capture proof) to clear `NBA_STARTING_ROTATION_NOT_CONFIRMED`.
3. Complete Nov 24 bundle provenance, then independent SIRT review before any certification/promotion claim.
