# P0 validation evidence scoreboard — 2026-12-08 ~14:30 UTC

Label: **VALIDATION_NOT_PRODUCTION** (Supabase `wow-engine-validation` / `iczfhsmjrrafhvcpmqhr`).
Checked `main` SHA: `63e343f9b7d98b6ea54a9800f2c311b228770a6c`.
Render live engine/worker deploys: same SHA (`dep-dcc0crpksfps73cnn8g0` / `dep-dcc0crpksfps73cnnabg`).
`can_execute=false`. `V17_TERMINAL_REDUCER` unchanged. No merges/deploys from this agent.
Issue comments: **blocked** (GitHub App token FORBIDDEN / 403). This draft PR is the durable evidence handoff.

## Scoreboard

| Issue | Status | Evidence IDs / SHA | Next action | PR opened? |
|---|---|---|---|---|
| #3061 NFL settlements | VALIDATION_READBACK_PASS | First post-#3057 hour 20:00–21:00Z: **60/60** `VOID_PLAYER_DNP`; sample outcome_ids below; unique index `uq_wow_outcomes_prediction_id`; **0** duplicate prediction_ids. Later 05–06Z: **110** non-void HIT/settle rows. | Optional authenticated PRODUCTION readback of same IDs if binding differs from validation. No code defect shown. | No (evidence only) |
| #1988 NBA props | BLOCKED_WITH_EXACT_REASON | `wow_prop_evidence_snapshots` NBA rows = **0**. First failing stage: `nba_prop_pregame_sources_ready()` → `NBA_OFFICIAL_SOURCE_RIGHTS_MISSING` (+ historical CDN 403). Receipt: `artifacts/wow-engine/v17/receipts/WOW_MTCE_001_NBA_PROP_POINTS_FORWARD_EVIDENCE_STATUS.json`. | Obtain reviewed NBA official source permits + authentic pregame book line; do not invent lines / waive rights. | No (no demonstrated code defect to weaken) |
| #3059 NFL moneyline | INTENTIONAL_HOLD | Event `2026_13_DAL_SEA`; artifact `NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb`; latest row `event_prediction_id=c6ab89aa-f8cf-423c-add9-7e6f643bc06f`; `model_probability_publishable=false`. Code path: `FINAL_REFRESH_MATERIAL_SOURCE_CHANGED` when remote schedule sha ≠ prior; stage then `NFL_FINAL_REFRESH_SOURCE_PROOF_UNPROVEN`. #3063 remains docs-only. | Keep holds. Trace only if producer emits false material-change without remote recheck proof. | No |
| #433 NBA certification | TIP_AND_FEATURES_BLOCKED | Approved window seasons 2024–2026: **3970** games; **tip populated = 0**; **missing pregame features = 19** (IDs below). Draft #3067 owns producer work — not edited. | Trusted tip-time backfill from official source timestamps; typed exclusion/rebuild for the 19; do not invent `scheduled_start_utc`. | No (coordinate with #3067) |
| #1952 NHL moneyline | GATE_FAIL_N_LT_50 | Forward settlements NHL **n=27** (`FORWARD_GRADED_N_27_LT_50`); captures=36; timeline receipts exist (e.g. 2025–26 settled_n=1312) but prospective graded sample <50. Inactive NBA/WNBA calibrators ≠ NHL publishable LB. | Accumulate ≥50 prospective graded rows + calibrated lower bound before certification claim. | No |
| #1950 NBA moneyline | PRE_TIP_INVENTORY | PropLine MATCHED: `espn-401937079` BOS@ATL and `espn-401937080` SAS@MEM; both teams `status=expected` (starters **not** confirmed); `observe_only=true`; sha256 `6589cf7ccafd560d9ffc6250c0cdc831d8471531b2cb467787b6487c24e9b19a`. No Action moneyline score receipt. Near-tip check ~23:47Z / 5:47pm CT. | Re-probe near tip; claim score only with Action receipt. | No |
| #1021 Engineering autonomy | PARTIAL — cycles exist; PRT noise | Schedule `wow-engineering-24x7` successes include consecutive unattended runs e.g. `47841752631` (2026-12-07T14:25Z) then `47980739560` (2026-12-08T03:41Z). Render cron `wow-v17-dispatcher-slot-recovery` (`crn-dc08cf8m7kps73d7rdg0`) finished successfully 13:45 / 14:00 / 14:15Z. `pull_request_target` runs still `startup_failure` with empty jobs. | Treat schedule + slot-recovery as the two unattended successes; triage PRT startup_failure separately if it blocks closure. | No in this pass |
| #3060 Cross-sport training | RESEARCH_ONLY_CONFIRMED | Draft #3065 / artifact notes: 290-game 2026 holdout; all non-degenerate 95% CIs cross zero (Brier/log-loss/accuracy). No promotion. | Leave research-only. | No |

## #3061 detail (VALIDATION_NOT_PRODUCTION)

Post-#3057 merge (`2026-12-07T20:03:56Z`) first hourly cohort:

- Window: `2026-12-07 20:00–21:00Z`
- `batch_count=60`, `distinct_predictions=60`, `distinct_outcomes=60`, `voids=60`, `dnp_voids=60`
- Sample outcome_ids:
  - `7428aca8-a5a6-4064-b66d-fc803358e6cb`
  - `528f661e-989d-4e1c-b16f-5a350407221e`
  - `52542f83-b5dc-4d3e-990b-81ca5cb495f8`
  - `34287d58-1694-4340-8d59-4c49e2435446`
  - `660eaf83-6559-4a0a-9c41-293747127a22`
  - `f294f51a-e651-4355-9b02-68f16c1ee3d0`
  - `0e789a07-7a14-4ea4-859d-115178a67e1e`
  - `0887ec7d-1f26-4384-bcae-f81af8577618`
- Duplicate protection: unique index `uq_wow_outcomes_prediction_id`; duplicate scan returned **[]**.

## #433 missing-feature game_ids (19)

Regular early-season (11):
`espn-401584691` … `espn-401584719` (2023-10-25..28).

Likely All-Star / special (8):
`espn-401623259`, `espn-401752955`, `espn-401752956`, `espn-401752957`, `espn-401838140`, `espn-401838141`, `espn-401838142`, `espn-401838143`.

## Production binding note

Render engine env includes `SUPABASE_URL` / `SUPABASE_SERVICE_KEY` (values not read). This scoreboard does **not** claim production equivalence unless an independent binding attestation proves the same project ID. Validation results remain labeled VALIDATION_NOT_PRODUCTION.
