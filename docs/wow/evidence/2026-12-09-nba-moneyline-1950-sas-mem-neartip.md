# #1950 NBA moneyline SAS@MEM near-tip — 2026-12-09 ~02:15–02:20 UTC

Label: **VALIDATION_NOT_PRODUCTION** (Supabase `wow-engine-validation` / `iczfhsmjrrafhvcpmqhr`).
Render production binding of `SUPABASE_URL` not independently attested in this pass; keys are present on the LIVE engine, values unread. DB claims below are validation only.

`can_execute=false`. No gates weakened. No publication. No invented Action receipts.
Agent: `bc-09c9c723-ea30-540b-947d-6c16b525beb6`.
Prior near-tip branch (BOS@ATL-focused): `cursor/p0-1950-neartip-4a78` @ `37d7d786` — not rewritten.

## LIVE deploy

| Service | Deploy id | Commit SHA | Status |
|---|---|---|---|
| `wow-governed-probability-engine` (`srv-da7sa9gu01pc73brt80g`) | `dep-dcc6cgfavr4c7388c770` | `1abcc4095426839420ca5af69167b15ce89ee53d` | **live** |

Reconfirmed LIVE `1abcc409…` at probe time (same SHA as parent 02:15:47Z attestation).

## Tip clock

| Event | Tip (UTC) | Probe | minutes_before_tip |
|---|---|---|---|
| SAS@MEM `espn-401937080` | `2026-12-09T02:30:00Z` | ~02:15:47Z | **14.2** (PropLine observation) |
| BOS@ATL `espn-401937079` | `2026-12-09T00:00:00Z` | post-tip (any after 00:00Z) | tip already passed |

Source for SAS tip: Daily identity `commence_time_utc=2026-12-09T02:30Z` and `wow_v17_nba_capture_observations.event_start_time_utc`.

## 1) PropLine lineup / starter status (SAS@MEM)

Source: Render app logs `WOW_NBA_PROPLINE_LINEUP_OBSERVATION` on `srv-da7sa9gu01pc73brt80g`, probe `PROPLINE_NBA_LINEUPS_V2`, `observe_only=true`, `can_execute=false`.

### Near-tip fetch — `fetched_at=2026-12-09T02:15:46.672401+00:00`, `sha256=a2b7ce02768a2f7aefa1ce13b170dc96e7a7342e17cc302fb14fbb8588b1ac0b`, `http_status=200`, `status=MATCHED`

**SAS@MEM `espn-401937080`** (`minutes_before_tip=14.2`):

- SAS: `status=confirmed`, `player_statuses={confirmed:17}`, `player_roles={bench:7, inactive:5, starter:5}`, `updated_at=2026-12-09T02:07:54.981160Z`
- MEM: `status=confirmed`, `player_statuses={confirmed:18}`, `player_roles={bench:7, inactive:6, starter:5}`, `updated_at=2026-12-09T02:07:54.981160Z`
- PropLine `event_id=991719`, `source_game_id=0022601230`

### Contrast — earlier same-day 01:46Z still team-status **expected**

`fetched_at=2026-12-09T01:46:36.481802+00:00`, `sha256=f4c0e9fed3b0a014ee4d4d35594dcd055b7a44d3bce167c94e8a1deead821931`, `minutes_before_tip=43.4`:

- SAS: `status=expected`, `player_statuses={confirmed:12, expected:5}` (`updated_at=01:41:33.274973Z`)
- MEM: `status=expected`, `player_statuses={confirmed:13, expected:5}` (`updated_at=01:39:31.819455Z`)

Starters flipped to **confirmed** between 01:46Z and 02:15Z (`updated_at` jump to `02:07:54.981160Z`).

## 2) Moneyline scored? Action / immutable receipt

**No Action-published moneyline score** for SAS@MEM or BOS@ATL.

Proof (VALIDATION_NOT_PRODUCTION):

- `wow_event_predictions` for `espn-401937079` / `espn-401937080`: **0 rows**
- `wow_action_invocation_receipts` for these ESPN ids as publish targets: **none**
- Near-window `scoreWowTeamEventRequest` Action receipts (`00:21Z`, `01:44Z`) carry `request_id=nba-acceptance-dryrun-20261205` / `can_execute=false` — dry-run acceptance, **not** these slate games' publish receipts

### Near-tip Daily HELD receipt — SAS@MEM (02:15–02:20Z)

`wow_v17_daily_run_row_detail` run `v17-daily-5a430176-772b-40cd-b2ff-6c4fd9b62a66`, `captured_at=2026-12-09 02:15:50.273902+00`, `caller_class=INTERNAL_AUTOMATION`, `request_trace_id=d82e1404-936a-4dec-a9f4-1177d6b1f1cc`, `accepted_at_utc=2026-12-09T02:15:37.613233+00:00`, `can_execute=false`:

| Event | row_status | typed code | blockers | model_invoked | probability_publishable | prediction_id / raw_probability |
|---|---|---|---|---|---|---|
| `espn-401937080` SAS@MEM | **HELD** | `MODEL_UNAVAILABLE` | `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED` | false | false | null / null |

Additional SAS@MEM fields from same HELD detail:

- `probability_visibility_status=BLOCKED_UNSCORED`
- `backend_route_status=SPORT_SPECIFIC_TEAM_EVENT_ADAPTER_NOT_REGISTERED`
- `sport_parity_contract.certification_status=CANDIDATE_REGISTERED_UNCERTIFIED`
- readiness blockers include `NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE`, `TEAM_EVENT_CERTIFICATION_NOT_ACTIVE`
- `feature_timestamp=2026-12-09T02:15:46.672545+00:00`, `source_snapshot_id=sha256:97c3c6eedfe3e10b145a5ea3b606d6c4d5b05dfb2c155e3ae6f97301140a4f77`

Engine corroboration immediately before Daily capture:

- `2026-12-09T02:15:47.016Z` `WOW_V17_INTERACTIVE_STAGE route=/score-team-event stage=research-barrier event_key=NBA:espn-401937080 … can_execute=false`
- `2026-12-09T02:15:56.187Z` `POST /internal/v17/daily-snapshot` → 200

### Contrast — 01:46Z Daily still rotation-hold

Run `v17-daily-c1213bdf-8f34-4728-bdda-c6a874c7fbea`, `captured_at=2026-12-09 01:46:44.034917+00`:

| Event | row_status | typed code | blockers |
|---|---|---|---|
| `espn-401937080` SAS@MEM | **HELD** | `MODEL_INPUTS_INSUFFICIENT` | `NBA_STARTING_ROTATION_NOT_CONFIRMED` |

Same pattern as BOS@ATL earlier: once PropLine starters are **confirmed**, Daily advances from rotation-insufficient into certification `MODEL_UNAVAILABLE` / `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED` without scoring.

### Dispatcher (not a score path)

`wow-v17-dispatcher-slot-recovery` cron ran ~02:15:30–02:16:10Z with `can_execute=false`; slots reported `SLOT_NOT_DUE` (including `wow-v17-team-event-recoverable-refresh`). No moneyline publish.

### Shadow (not Action)

`wow_nba_candidate_forward_shadow` retains prior SHADOW rows for these events (`probability_publishable=false`, `can_execute=false`). These are **not** governed Action publish receipts.

## 3) BOS@ATL post-tip (`espn-401937079`, after 00:00Z)

- Last Daily moneyline row remains the pre-tip HELD at `2026-12-08 23:46:59.352518+00`: `MODEL_UNAVAILABLE` / `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED` / `BLOCKED_UNSCORED` / `event_status=PREGAME`
- **No** Daily `wow_v17_daily_run_row_detail` rows for `espn-401937079` with `captured_at >= 2026-12-09 00:00:00Z`
- **No** Render engine app logs matching `401937079` in `00:00–02:30Z`
- **No** Action publish score for this event; `wow_event_predictions` still empty

Post-tip disposition for BOS@ATL: continued hold evidence only from the final pre-tip Daily receipt; no late Action score observed.

## Disposition

**STARTERS_CONFIRMED_NO_SCORE** — SAS@MEM PropLine starters are **confirmed** (~14.2 min pre-tip) but Daily moneyline remains **HELD** / `BLOCKED_UNSCORED` on `MODEL_UNAVAILABLE` + `NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED` with null prediction/raw probability. Score path still research-barrier; `can_execute=false`. BOS@ATL shows no post-tip Action score and no further Daily rows after tip.
