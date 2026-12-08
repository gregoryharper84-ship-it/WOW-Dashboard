# #1950 NBA moneyline near-tip re-probe — 2026-12-08 ~23:49 UTC

Label: **VALIDATION_NOT_PRODUCTION** (Supabase `wow-engine-validation` / `iczfhsmjrrafhvcpmqhr`).
Render production binding of `SUPABASE_URL` not independently attested in this pass; keys are present on the LIVE engine, values unread. DB claims below are validation only.

`can_execute=false`. No gates weakened. No publication. No invented Action receipts.
Agent: `bc-f27a0812-18e8-5760-bf6c-65f6614e5cf3` (prior scoreboard agent `bc-5cf34866-df20-54c2-9789-f007ed1783e2`).

## LIVE deploy

| Service | Deploy id | Commit SHA | Status |
|---|---|---|---|
| `wow-governed-probability-engine` (`srv-da7sa9gu01pc73brt80g`) | `dep-dcc6cgfavr4c7388c770` | `1abcc4095426839420ca5af69167b15ce89ee53d` | **live** |
| `wow-agent-worker` (`srv-dapkbc0473hc73c1978g`) | `dep-dcc6cgmc6qcc73cfjaog` | `1abcc4095426839420ca5af69167b15ce89ee53d` | **live** |

Earlier-today scoreboard cited LIVE `63e343f9…`. Current LIVE advanced to `1abcc409…` (NCAAF #433 forward-gate / #3098), finished ~20:21Z.

## Tip clock (probe ~23:49Z)

| Event | Tip (UTC) | minutes_before_tip @ ~23:49Z |
|---|---|---|
| BOS@ATL `espn-401937079` | `2026-12-09T00:00:00Z` | **~10.8** |
| SAS@MEM `espn-401937080` | `2026-12-09T02:30:00Z` | **~160.8** |

Source for tip: `wow_v17_nba_capture_observations.event_start_time_utc` (latest rows `received_at` 23:46:31Z / 23:46:36Z) and Daily identity `commence_time_utc`.

## 1) PropLine lineup / starter status (exact fields)

Source: Render app logs `WOW_NBA_PROPLINE_LINEUP_OBSERVATION` on `srv-da7sa9gu01pc73brt80g`, probe `PROPLINE_NBA_LINEUPS_V2`, `observe_only=true`, `can_execute=false`.

### Latest near-tip fetch — `fetched_at=2026-12-08T23:46:31.246536+00:00`, `sha256=d3d24286e3cd2ab031404fe223b50ec6a46de93553ea20976517d4117a2f04a1`, `http_status=200`, `status=MATCHED`

**BOS@ATL `espn-401937079`** (`minutes_before_tip=13.5` at log time):

- BOS: `status=confirmed`, `player_statuses={confirmed:17}`, `player_roles={bench:9, inactive:3, starter:5}`, `updated_at=2026-12-08T23:35:54.509377Z`
- ATL: `status=confirmed`, `player_statuses={confirmed:18}`, `player_roles={bench:7, inactive:6, starter:5}`, `updated_at=2026-12-08T23:35:54.509377Z`
- PropLine `event_id=991179`, `source_game_id=0022601229`

**SAS@MEM `espn-401937080`** (`minutes_before_tip=163.5` at log time):

- SAS: `status=expected`, `player_statuses={expected:5}`, `player_roles={starter:5}`, `updated_at=2026-12-08T11:02:11.246160Z`
- MEM: `status=expected`, `player_statuses={expected:5}`, `player_roles={starter:5}`, `updated_at=2026-12-08T17:57:41.762532Z`
- PropLine `event_id=991719`, `source_game_id=0022601230`

### Contrast vs earlier same-day observations (still `status=expected` for both teams on both games)

Examples (same log prefix; payload sha then `2d1bdb27…`):

- 22:46:45Z BOS@ATL `minutes_before_tip=73.2` — both teams `status=expected`, BOS/ATL `updated_at=2026-12-08T11:02:11.246160Z`
- 22:46:45Z SAS@MEM `minutes_before_tip=223.2` — both `status=expected` (SAS `11:02:11Z`, MEM `17:57:41Z`)

Starters for BOS@ATL flipped to **confirmed** between the 22:46Z and 23:46Z PropLine fetches (`updated_at` jump to `23:35:54.509377Z`).

## 2) Moneyline scored? Action / immutable receipt

**No Action-published moneyline score** for either ESPN id.

Proof:

- `wow_predictions` for `espn-401937079` / `espn-401937080`: **0 rows** (VALIDATION_NOT_PRODUCTION).
- `wow_event_predictions` for those ids: **0 rows**.
- `wow_pick_request_row_states` for those ids: **0 rows**.
- `wow_action_invocation_receipts` in `23:40–00:05Z`: **[]** (no near-tip Action invocation).
- Earlier today `scoreWowTeamEventRequest` Action receipts exist with `request_id=nba-acceptance-dryrun-20261205` / `can_execute=false` — dry-run acceptance, not these slate games' publish receipts.

### Near-tip Daily HELD receipts (not publication)

`wow_v17_daily_run_row_detail` run `v17-daily-df1f2d9b-7959-4627-be9e-8f9306f08068`, `captured_at=2026-12-08 23:46:59.352518+00`, `caller_class=INTERNAL_AUTOMATION`, `request_trace_id=f9640e1e-377f-4f4a-9966-ce21ec4b9b38`, `can_execute=false`:

| Event | row_status | typed code | blockers | model_invoked | probability_publishable | prediction_id / raw_probability |
|---|---|---|---|---|---|---|
| `espn-401937079` BOS@ATL | **HELD** | `MODEL_UNAVAILABLE` | `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED` | false | false | null / null |
| `espn-401937080` SAS@MEM | **HELD** | `MODEL_INPUTS_INSUFFICIENT` | `NBA_STARTING_ROTATION_NOT_CONFIRMED` | false | false | null / null |

Additional BOS@ATL fields from same HELD detail (excerpt):

- `probability_visibility_status=BLOCKED_UNSCORED`
- `backend_route_status=SPORT_SPECIFIC_TEAM_EVENT_ADAPTER_NOT_REGISTERED`
- `sport_parity_contract.certification_status=CANDIDATE_REGISTERED_UNCERTIFIED`
- readiness blockers include `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE`
- `feature_timestamp=2026-12-08T23:46:31.246669+00:00`, `source_snapshot_id=sha256:9b4e337b94f2ca4355dbaebb05ccfcdc1e7947f0d781e3aded30184aae0e2d93`

SAS@MEM same run also: `retry_required=true`, `recoverable_hold=true`, `candidate_state=HELD_PENDING_MODEL_INPUTS`, `backend_route_status=SPORT_SPECIFIC_TEAM_EVENT_BRIDGE_BLOCKED`.

Earlier Daily runs today (20:28Z → 22:47Z) held **both** events on `MODEL_INPUTS_INSUFFICIENT` / `NBA_STARTING_ROTATION_NOT_CONFIRMED`. Only the 23:46Z pass advanced BOS@ATL past rotation into the certification `MODEL_UNAVAILABLE` hold.

### Shadow (not Action)

`wow_nba_candidate_forward_shadow` has SHADOW rows (`probability_publishable=false`, `can_execute=false`):

- `espn-401937079` created `2026-12-07 13:33:52Z`, artifact `NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z`
- `espn-401937080` created `2026-12-08 13:33:31Z`, same artifact

These are **not** governed Action publish receipts.

## 3–5) Capture / log corroboration

- Hourly `wow_v17_nba_capture_observations` continued through 23:46Z for both events (`attestation_policy=SUPABASE_SERVER_CLOCK_NBA_OBSERVATION_V2`, `can_execute=false`).
- Engine log at 23:46:31Z: `WOW_V17_INTERACTIVE_STAGE route=/score-team-event stage=research-barrier event_key=NBA:espn-401937079 … can_execute=false` immediately before the PropLine confirmed observation for the same event.

## Disposition

**STARTERS_CONFIRMED_NO_SCORE** — BOS@ATL PropLine starters are **confirmed** (~13.5 min pre-tip) but Daily moneyline remains **HELD** / `BLOCKED_UNSCORED` on `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED` with no Action prediction receipt. SAS@MEM still PropLine **expected** and held on `NBA_STARTING_ROTATION_NOT_CONFIRMED`.
