# NBA production acceptance checklist — 2026-12-05

`can_execute=false`. This is not `production_verified`.

## Live runtime

| Gate | Evidence | Status |
|------|----------|--------|
| Serving SHA | `84c42ec170984d2365e15266468e11625a18f39f` on `wow-governed-probability-engine` + worker | PASS |
| `WOW_V17_ACTIVE` | production env | PASS |
| ESPN scoreboard auth | `WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED=true` (web+worker) | PASS (env present) |
| ESPN personnel auth | `WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED=true` (web+worker) | PASS (env present) |
| Dry-run / no execution | every receipt `can_execute=false` | PASS |

## Authenticated Action score (producer-bound)

| Gate | Evidence | Status |
|------|----------|--------|
| Auth path | Render cron `crn-dc9oeiuk1f9s73fjgkr0` with `WOW_ACTION_API_KEY` via `fromService` from web | PASS |
| Route | `POST /score-team-event-request` HTTP 200 | PASS |
| Caller | `wow_action_invocation_receipts`: `caller_class=ACTION_API_KEY`, `request_id=nba-acceptance-dryrun-20261205` | PASS |
| Event | ESPN `401909452` / `espn-401909452` BOS@DET, `2026-12-06T00:30:00Z`, slate `2026-12-05` | PASS |
| Terminal | row `HELD` / `MODEL_INPUTS_INSUFFICIENT` / `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` | HELD (typed) |
| Publication | `probability_publishable=false`, row-scoped only | PASS (fail-closed) |

Cron runs (successful): `…-1796441983`, `…-1796442192` (post ESPN reassert redeploy). Receipt JSON: `nba-acceptance-dryrun-20261205.json`.

## Certification replay (frozen Nov 24 pair)

| Gate | Evidence | Status |
|------|----------|--------|
| Pair | logistic `NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z` + Platt `NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z` | PASS (identity) |
| `POST /internal/v17/team-event-certification-replay` | HTTP 200; NBA `numerical_replay_status=PASS` | PASS (numerical) |
| Bundle | `exact_bundle_match=false`; status `REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE` | HOLD |
| Bundle blockers | `CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE`, `SOURCE_PROVENANCE_NOT_CERTIFIED` | HOLD |
| Basketball replay | `BASKETBALL_CERTIFICATION_REPLAY_COMPLETE`; NBA still `SHADOW` / `CERTIFICATION_REPLAY_REQUIRED` | HOLD |
| Auto cert / promo | both false | PASS (inert) |

## Explicitly not claimed

- `production_verified`
- certification active / promotion
- publishable NBA team-event probability
- hydration dependency satisfied on the live score path (still typed `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` after auth)

## Next gates (engineering / SIRT)

1. Clear live score-path canonical hydration (install/producer validation) so the hold advances past `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE` (expected next typed hold: rotation/lineup if capture works).
2. Complete artifact corpus / source provenance binding for Nov 24 pair, then independent SIRT review.
3. Only then revisit publication / `production_verified`.
