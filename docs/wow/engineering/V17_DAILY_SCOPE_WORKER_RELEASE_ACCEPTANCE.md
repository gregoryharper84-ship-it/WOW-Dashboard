# V17 Daily scoped-worker release acceptance

**Purpose:** Prove that the worker-contract migration preserves legacy unscoped claims and that the exact deployed PROP_SCOPE_V1 worker can complete a real scoped child before the scoped submit route is exposed.

**This is a runbook only.** No production migration, queue insert, RPC claim, deployment or environment change is authorized by this document. Prefer an isolated validation database first. Production canary mutations require explicit owner approval.

## Release gates

All gates are mandatory:

1. Apply the worker-contract migration in the approved validation environment.
2. Verify one-argument legacy RPC compatibility: a call supplying only p_lease_seconds defaults to LEGACY_V1 and cannot claim scoped rows.
3. Verify a real unscoped continuity canary claimed with LEGACY_V1 and cleanly terminalized with OWNER_LEGACY_CONTINUITY_CANARY.
4. Deploy the exact accepted worker SHA.
5. Insert one bounded scoped NBA child into the existing queue (not through the scoped submit route, which is intentionally held until canaries pass).
6. Observe the live worker claim and complete that child. Verify claimed_worker_contract=PROP_SCOPE_V1 and claimed_worker_sha equals the exact Render SHA.
7. Confirm wow_v17_daily_scope_worker_contract_ready() returns contract=PROP_SCOPE_V1, both canary booleans true, and scoped_worker_sha equal to the deployed SHA.
8. Verify the serving process has a live worker task and a recent successful claim probe whose SHA matches.
9. Only then may the scoped submit endpoint accept normal scoped requests.

## 1. Legacy one-argument continuity canary

The one-argument call is intentionally preserved by PostgreSQL defaults. In an isolated validation DB, after ensuring no older unscoped queue rows are ahead of the canary, insert a harmless unscoped row:

```sql
with payload as (
  select jsonb_build_object(
    'requested_slate_date', current_date::text,
    'requested_timezone', 'America/Chicago',
    'lanes', '[]'::jsonb,
    'max_props', 0,
    'max_team_events', 0,
    'response_mode', 'COMPACT'
  ) as value
)
insert into public.wow_v17_daily_async_runs
  (run_id, idempotency_key, request_hash, request_payload, run_status, can_execute)
select
  'owner-legacy-continuity-' || gen_random_uuid()::text,
  null,
  encode(digest(value::text, 'sha256'), 'hex'),
  value,
  'QUEUED',
  false
from payload
returning run_id;
```

Call the legacy signature with exactly one argument:

```sql
select public.wow_claim_v17_daily_async_run(900);
```

Verify the receipt reports CLAIMED, worker_contract=LEGACY_V1 and worker_sha is null. Capture run_id and lease_token. Cleanly terminalize the canary using the existing failure RPC with p_max_attempts=1:

```sql
select public.wow_fail_v17_daily_async_run(
  '<run_id>',
  '<lease_token>'::uuid,
  'OWNER_LEGACY_CONTINUITY_CANARY',
  1
);
```

Verify the row is FAILED, claimed_worker_contract=LEGACY_V1, request_payload has no prop_scope, and last_error_code=OWNER_LEGACY_CONTINUITY_CANARY. This is a deliberate test failure receipt, not a production incident.

## 2. Real scoped-child canary

After deploying the exact accepted worker SHA, insert one bounded scoped NBA child directly into the existing queue in the validation environment. This bypasses only the not-yet-open scoped submit endpoint; it does not bypass worker admission or model governance.

```sql
with payload as (
  select jsonb_build_object(
    'requested_slate_date', current_date::text,
    'requested_timezone', 'America/Chicago',
    'lanes', '["PROPS"]'::jsonb,
    'max_props', 1,
    'max_team_events', 0,
    'response_mode', 'COMPACT',
    'prop_scope', jsonb_build_object(
      'sport', 'NBA',
      'offset', 0,
      'manifest_hash', null
    )
  ) as value
)
insert into public.wow_v17_daily_async_runs
  (run_id, idempotency_key, request_hash, request_payload, run_status, can_execute)
select
  'owner-scoped-worker-canary-' || gen_random_uuid()::text,
  null,
  encode(digest(value::text, 'sha256'), 'hex'),
  value,
  'QUEUED',
  false
from payload
returning run_id;
```

Wait for the new worker to claim and complete the row. Verify:
- run_status=COMPLETED;
- claimed_worker_contract=PROP_SCOPE_V1;
- claimed_worker_sha equals the exact accepted Render deployed SHA;
- result_payload.can_execute=false;
- the worker claim receipt's worker_contract and worker_sha match the row.

A HELD or empty sport-scope result may still demonstrate worker transport, but it must not be represented as a completed model scan or full-board acquisition.

## 3. Readiness receipt

Run:

```sql
select public.wow_v17_daily_scope_worker_contract_ready();
```

Expected only after both canaries pass:
- contract = PROP_SCOPE_V1;
- scoped_child_claim_verified = true;
- legacy_unscoped_continuity_verified = true;
- scoped_worker_sha = exact deployed Render SHA;
- can_execute = false.

The application additionally checks its live worker task, Render SHA, recent successful claim probe and claim-probe SHA. Any mismatch keeps scoped submission closed.

## 4. Rollback order

1. Stop/hold scoped submissions first (the readiness gate fails closed if required receipts are absent or worker SHA/probe is invalid).
2. Keep the worker-aware claim RPC installed while any scoped row is QUEUED or RUNNING.
3. Drain or leave scoped rows held; do not rewrite terminal rows or erase receipts.
4. Roll back application code only after no scoped work remains.
5. Restore a legacy-only claim RPC last, and only after confirming no scoped queue rows remain.
6. Never restore the original unfiltered claim RPC while a scoped row exists; that would allow a legacy worker to claim scoped payloads.

## 5. Evidence packet

Attach:
- migration version and validation database identity;
- exact Render deployed SHA;
- legacy one-argument claim receipt and terminal row;
- scoped child run_id, completion readback, claimed contract and claimed SHA;
- readiness RPC output;
- application worker-readiness receipt and timestamps;
- proof can_execute=false and V17_TERMINAL_REDUCER;
- rollback operator and verification.

No scoped route is considered accepted on the basis of a constant migration marker, static tests alone, or a worker process that has not made a successful SHA-matched claim.
