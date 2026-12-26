# NFL prop production probe runbook

This runbook captures one production receipt for #2838 (canonical incident #2020) with the local tools in PR #3350. It does not change the disposition. Keep **PRODUCTION_NOT_VERIFIED** until an independent reviewer accepts the receipt.

Use the PR #3350 scripts at the commit that includes the scoring-row field preflight. Earlier head `e6311d9fffb8986e36718bf4c58f4db14a3357b8` is not safe for this run: its converter omits `sport` and its probe sends two fields that `/score-pick-request` forbids (HTTP 422). The scripts are not deployed. Do not merge PR #3350, deploy code, or write to `main` for this run.

## Before you start

- Use a current, unplayed NFL slate. Do not invent rows or reuse past games.
- Get `WOW_ACTION_API_KEY` from the owner. Only this key is required. Keep it in the shell environment. Never write it in a file, receipt, commit, or issue comment.
- Use the reviewed production URL. Default: `https://wow-governed-probability-engine.onrender.com`. Export `WOW_SERVICE_URL` only if the owner approves another reviewed URL.

Run all commands from `artifacts/wow-engine` in bash. Run the offline checks:

```bash
python3 v17/nfl_prop_slate_to_rows.py --self-test
python3 v17/staged_nfl_prop_replay.py --self-test
```

Expect `SELF_TEST_PASS checks=13 no_network=true` and `SELF_TEST_PASS checks=23 no_network=true`. Stop if the counts differ.

The slate file needs `can_execute: false` and a non-empty `lines` list. Each line needs `row_key` (line key, no direction suffix), `player`, `stat_type`, numeric `line`, and `available_directions` (`MORE` and/or `LESS`). Give `team` and `opponent` that match an events entry, or put `event_id` and `event_start_time` on the line.

Use a new run directory for each attempt:

```bash
RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)
BASE_DIR="wow-nfl-prop-replay-receipts/$RUN_ID"
SLATE=/path/to/current-nfl-slate.json
EVENTS=/path/to/events.json
ROWS="$BASE_DIR/rows.json"
```

`EVENTS` is optional when the slate has its own `events` list or each line has event fields; in that case omit `--events` in Step 1.

## 1. Build rows with the converter

```bash
python3 v17/nfl_prop_slate_to_rows.py \
  --slate "$SLATE" \
  --events "$EVENTS" \
  --out "$ROWS"
```

Expect exit `0` and `"status": "CONVERTED"`. Each row has `sport: "NFL"` and only fields accepted by the scoring model. The converter stops with exit `3` and writes no output on missing, unresolved, ambiguous, or duplicate event data. Team matching folds case and punctuation only; it has no alias table. If team names and event codes differ, put `event_id` and `event_start_time` on each line. Do not edit `rows.json` after conversion: the receipt binds its byte count and SHA-256.

## 2. Run the identity dry run first

In bash, load the key without putting it in shell history:

```bash
read -rsp "WOW_ACTION_API_KEY: " WOW_ACTION_API_KEY; echo
export WOW_ACTION_API_KEY
```

The dry run calls `/health` and the identity route. It does not call `/score-pick-request`.

```bash
DRY_DIR="$BASE_DIR/dry-run"
python3 v17/staged_nfl_prop_replay.py \
  --request-file "$ROWS" \
  --out-dir "$DRY_DIR" \
  --dry-run
```

Expect exit `0` and `$DRY_DIR/replay-receipt.json` with:

- `status == "DRY_RUN_PREPARED_NO_SCORING"` and `scoring_performed is false`
- `event_identity.rows_resolved == prepared_rows == event_identity.rows_in`
- `event_identity.rows_blocked == 0` and `identity_holds == []`
- Every `event_identity.resolutions[*]` has `status == "PASS"` and a `canonical_event_id` in the form `YYYY_WW_AWAY_HOME`

The probe checks the row contract before identity and scoring calls. A missing required field or an unknown field stops with `SLATE_FILE_INVALID` and exit `3`. The dry run can exit `0` when only some rows resolve. Stop if any row is blocked. Fix the slate or identity data, use a new `RUN_ID`, and repeat.

## 3. Run the full capture

```bash
FULL_DIR="$BASE_DIR/full"
python3 v17/staged_nfl_prop_replay.py \
  --request-file "$ROWS" \
  --out-dir "$FULL_DIR"
```

Expect exit `0` and stdout `{"disposition": "PRODUCTION_NOT_VERIFIED", "production_verified": false, "status": "EVIDENCE_CAPTURED"}`. The receipt is `$FULL_DIR/replay-receipt.json`.

If any step stops, keep the receipt, do not post it as accepted evidence, and use a new `RUN_ID` for the next attempt. Probe exit codes:

| Exit | Meaning |
|------|---------|
| `2` | Missing `WOW_ACTION_API_KEY`. No network call was made. |
| `3` | Input, identity, credential, or production request stop |
| `4` | Reconciliation, terminal-state, or `can_execute` stop |
| `5` | Missing deployed SHA or transport failure |

After the capture, unset the key even after a failed run:

```bash
unset WOW_ACTION_API_KEY
```

## 4. Check, post, and keep `PRODUCTION_NOT_VERIFIED`

Open `$FULL_DIR/replay-receipt.json` and check the [acceptance checklist on #2020](https://github.com/gregoryharper84-ship-it/WOW-Dashboard/issues/2020#issuecomment-8038550986):

| Check | Required receipt value |
|---|---|
| Capture and guardrails | `receipt_type == "WOW_NFL_PROP_REPLAY"`; `status == "EVIDENCE_CAPTURED"`; `scoring_performed is true`; `production_verified is false`; `disposition == "PRODUCTION_NOT_VERIFIED"`; `independent_acceptance_required is true`; `DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS is true`; `terminal_authority == "V17_TERMINAL_REDUCER"` |
| `can_execute` | `can_execute is false` at top level, in `event_identity`, in `reconciliation`, and in every `reconciliation.terminal_states[*].can_execute` |
| Deployment and inputs | `health.http == 200`; `health.runtime_generation == "V17_ACTIVE"`; non-empty `health.deployed_sha == inputs.deployed_sha`; after `git fetch origin main`, `975da730b` is an ancestor of that SHA and the SHA is on `origin/main`; `inputs.request_file_sha256` is 64 lowercase hex characters and matches `sha256sum "$ROWS"`; `inputs.request_file_bytes` matches the file size; `inputs.service_url` is the reviewed production URL |
| Event identity | `event_identity.endpoint == "/v17/nfl-event-identity/resolve"`; `event_identity.accepted_scoring_form == "{season}_{week:02d}_{away}_{home}"`; `event_identity.rows_in == slate.rows`; `event_identity.rows_resolved == prepared_rows == slate.rows`; `event_identity.rows_blocked == 0`; `identity_holds == []`; `len(event_identity.resolutions) == slate.lines`; every `event_identity.resolutions[*].status == "PASS"` with `canonical_event_id` matching `^[0-9]{4}_[0-9]{2}_[A-Z0-9]{2,3}_[A-Z0-9]{2,3}$`; the sum of `event_identity.resolutions[*].directions` equals `slate.rows` |
| Scoring and reconciliation | `reconciliation.rows_in == prepared_rows == event_identity.rows_resolved == slate.rows`; `reconciliation.balanced is true`; `reconciliation.rows_in == reconciliation.rows_completed + reconciliation.rows_held + reconciliation.rows_rejected`; `reconciliation.rows_without_terminal_state == []`; every `reconciliation.terminal_states[*].terminal_status` is `COMPLETED`, `HELD`, or `REJECTED`; `reconciliation.server_reconciliation_flags` is non-empty with every entry `true`. `rows_held` and `rows_rejected` may be nonzero, but must be terminal, included in the balance, and not blocked for unresolved event identity |
| Secret | Action key absent from the receipt and printed output |

Post one comment on #2020 with: UTC capture time; operator name; PR #3350 script commit; deployed SHA; receipt location and SHA-256; `inputs.request_file_sha256`, `inputs.request_file_bytes`, `inputs.service_url`; slate lines and rows; event-identity counts and canonical confirmation; reconciliation `rows_in`, `rows_completed`, `rows_held`, `rows_rejected`, `balanced`, terminal-state count, and server flags; and the guardrail values above. Compute both hashes with `sha256sum "$ROWS" "$FULL_DIR/replay-receipt.json"`. State that this is evidence capture, not acceptance.

Ask an independent reviewer (not the operator or an agent) to check the receipt against the #2020 checklist and post on #2020: `ACCEPTED` or `REJECTED` with reasons, reviewer name, UTC time, deployed SHA, receipt location and SHA-256, `inputs.request_file_sha256`, and reconciliation counts. Keep **PRODUCTION_NOT_VERIFIED** until that acceptance comment exists. Capturing a receipt, merging code, or deploying code is not acceptance. Only the owner or governance may change the disposition after acceptance. Keep PR #3350 open unless the owner gives a separate instruction.
