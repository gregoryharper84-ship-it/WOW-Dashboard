-- Route scoped Daily queue rows only to workers that declare the matching contract.
-- Legacy workers call with p_lease_seconds only; defaults preserve LEGACY_V1
-- and keep those callers restricted to unscoped queue rows.
-- New workers declare PROP_SCOPE_V1 and their exact deployed Render SHA.
--
-- The readiness RPC requires two real queue canaries: one completed scoped
-- child claimed by PROP_SCOPE_V1 and one explicit failed unscoped continuity
-- canary claimed via the one-argument LEGACY_V1 default. The serving
-- application additionally proves a live PROP_SCOPE_V1 worker task, a
-- successful recent claim probe and matching deployed SHA before submission.
--
-- Rollback order: fail closed/disable scoped submissions first; retain this
-- worker-aware claim RPC while any scoped row exists; drain or leave scoped
-- rows held; roll back application code only after scoped work is absent;
-- restore a legacy-only claim RPC last. Never restore the old unfiltered claim
-- RPC while scoped queue rows exist.

alter table public.wow_v17_daily_async_runs
    add column if not exists claimed_worker_contract text,
    add column if not exists claimed_worker_sha text;

drop function if exists public.wow_claim_v17_daily_async_run(integer);
drop function if exists public.wow_claim_v17_daily_async_run(integer,text);

create or replace function public.wow_claim_v17_daily_async_run(
    p_lease_seconds integer default 900,
    p_worker_contract text default 'LEGACY_V1',
    p_worker_sha text default null
)
returns jsonb
language plpgsql
security definer
set search_path to ''
as $function$
declare
    r public.wow_v17_daily_async_runs%rowtype;
    token uuid := gen_random_uuid();
    bounded_lease integer := greatest(60, least(coalesce(p_lease_seconds,900),3600));
    worker_contract text := upper(coalesce(nullif(trim(p_worker_contract),''),'LEGACY_V1'));
    worker_sha text := lower(nullif(trim(p_worker_sha),''));
begin
    if worker_contract = 'PROP_SCOPE_V1' and (
        worker_sha is null or worker_sha !~ '^[0-9a-f]{40}$'
    ) then
        raise exception 'DAILY_SCOPE_WORKER_SHA_REQUIRED';
    end if;

    select * into r
    from public.wow_v17_daily_async_runs
    where (
        run_status = 'QUEUED'
        or (run_status = 'RUNNING' and lease_expires_at is not null and lease_expires_at <= now())
    )
      and (
        coalesce(request_payload->'prop_scope','null'::jsonb) = 'null'::jsonb
        or worker_contract = 'PROP_SCOPE_V1'
      )
    order by submitted_at, run_id
    limit 1
    for update skip locked;

    if not found then
        return jsonb_build_object(
            'status','EMPTY',
            'worker_contract',worker_contract,
            'worker_sha',worker_sha,
            'can_execute',false
        );
    end if;

    update public.wow_v17_daily_async_runs
    set run_status = 'RUNNING',
        started_at = coalesce(started_at, now()),
        lease_expires_at = now() + make_interval(secs => bounded_lease),
        lease_token = token,
        attempt_count = attempt_count + 1,
        claimed_worker_contract = worker_contract,
        claimed_worker_sha = worker_sha,
        last_error_code = null
    where run_id = r.run_id;

    return jsonb_build_object(
        'status','CLAIMED',
        'run_id',r.run_id,
        'request_payload',r.request_payload,
        'lease_token',token,
        'lease_seconds',bounded_lease,
        'attempt_count',r.attempt_count + 1,
        'worker_contract',worker_contract,
        'worker_sha',worker_sha,
        'can_execute',false
    );
end;
$function$;

create or replace function public.wow_v17_daily_scope_legacy_compatibility_canary()
returns jsonb
language plpgsql
security definer
set search_path to ''
as $function$
declare
    canary_id text := 'owner-legacy-continuity-' || gen_random_uuid()::text;
    payload jsonb := jsonb_build_object(
        'requested_slate_date', current_date::text,
        'requested_timezone', 'America/Chicago',
        'lanes', '[]'::jsonb,
        'max_props', 0,
        'max_team_events', 0,
        'response_mode', 'COMPACT'
    );
    claim_receipt jsonb;
    fail_receipt jsonb;
    claim_token uuid;
begin
    if exists (
        select 1 from public.wow_v17_daily_async_runs
        where (
            run_status = 'QUEUED'
            or (run_status = 'RUNNING' and lease_expires_at is not null and lease_expires_at <= now())
        ) and submitted_at <= '1970-01-01'::timestamptz
          and coalesce(request_payload->'prop_scope','null'::jsonb) = 'null'::jsonb
    ) then
        raise exception 'DAILY_SCOPE_LEGACY_CANARY_QUEUE_ORDER_CONFLICT';
    end if;

    insert into public.wow_v17_daily_async_runs
        (run_id, idempotency_key, request_hash, request_payload, run_status, submitted_at, can_execute)
    values
        (canary_id, null, repeat('0',64), payload, 'QUEUED', '1970-01-01'::timestamptz, false);

    -- Deliberately call the one-argument legacy signature. Defaults must resolve
    -- to LEGACY_V1 and NULL worker SHA, and the claim predicate must remain unscoped.
    claim_receipt := public.wow_claim_v17_daily_async_run(900);
    if claim_receipt->>'status' <> 'CLAIMED'
       or claim_receipt->>'run_id' <> canary_id
       or claim_receipt->>'worker_contract' <> 'LEGACY_V1'
       or claim_receipt->'worker_sha' is distinct from 'null'::jsonb then
        raise exception 'DAILY_SCOPE_LEGACY_CANARY_CLAIM_FAILED';
    end if;

    claim_token := (claim_receipt->>'lease_token')::uuid;
    fail_receipt := public.wow_fail_v17_daily_async_run(
        canary_id, claim_token, 'OWNER_LEGACY_CONTINUITY_CANARY', 1
    );
    if fail_receipt->>'status' <> 'FAILED' then
        raise exception 'DAILY_SCOPE_LEGACY_CANARY_TERMINALIZE_FAILED';
    end if;

    return jsonb_build_object(
        'status','PASS',
        'run_id',canary_id,
        'worker_contract','LEGACY_V1',
        'worker_sha',null,
        'can_execute',false
    );
end;
$function$;

create or replace function public.wow_v17_daily_scope_worker_contract_ready()
returns jsonb
language sql
stable
security definer
set search_path to ''
as $function$
    select jsonb_build_object(
        'contract',
        case when
            exists (
                select 1
                from public.wow_v17_daily_async_runs
                where coalesce(request_payload->'prop_scope','null'::jsonb) <> 'null'::jsonb
                  and claimed_worker_contract = 'PROP_SCOPE_V1'
                  and claimed_worker_sha ~ '^[0-9a-f]{40}

revoke all on function public.wow_claim_v17_daily_async_run(integer,text,text) from public, anon, authenticated;
revoke all on function public.wow_v17_daily_scope_worker_contract_ready() from public, anon, authenticated;
revoke all on function public.wow_v17_daily_scope_legacy_compatibility_canary() from public, anon, authenticated;
grant execute on function public.wow_claim_v17_daily_async_run(integer,text,text) to service_role;
grant execute on function public.wow_v17_daily_scope_worker_contract_ready() to service_role;
grant execute on function public.wow_v17_daily_scope_legacy_compatibility_canary() to service_role;

comment on function public.wow_v17_daily_scope_legacy_compatibility_canary() is
'Owner-invoked bounded canary. Inserts one unscoped terminal audit row and calls the legacy one-argument claim RPC with its defaults. No model execution or market action. can_execute=false.';

comment on function public.wow_v17_daily_scope_worker_contract_ready() is
'Requires completed scoped PROP_SCOPE_V1 child and explicit LEGACY_V1 unscoped continuity canary. Caller must additionally verify live compatible worker task, recent successful claim probe and matching deployed SHA. can_execute=false.';

comment on function public.wow_claim_v17_daily_async_run(integer,text,text) is
'One-argument legacy callers use default LEGACY_V1 and can claim unscoped jobs only. PROP_SCOPE_V1 workers must supply exact 40-character deployed SHA and may claim scoped/unscoped jobs. Claim receipt persists contract and SHA. can_execute=false.';

notify pgrst, 'reload schema';

                  and run_status = 'COMPLETED'
            )
            and exists (
                select 1
                from public.wow_v17_daily_async_runs
                where coalesce(request_payload->'prop_scope','null'::jsonb) = 'null'::jsonb
                  and claimed_worker_contract = 'LEGACY_V1'
                  and claimed_worker_sha is null
                  and run_status = 'FAILED'
                  and last_error_code = 'OWNER_LEGACY_CONTINUITY_CANARY'
            )
        then 'PROP_SCOPE_V1' else 'SCOPE_CANARY_PENDING' end,
        'scoped_child_claim_verified',
        exists (
            select 1
            from public.wow_v17_daily_async_runs
            where coalesce(request_payload->'prop_scope','null'::jsonb) <> 'null'::jsonb
              and claimed_worker_contract = 'PROP_SCOPE_V1'
              and claimed_worker_sha ~ '^[0-9a-f]{40}

revoke all on function public.wow_claim_v17_daily_async_run(integer,text,text) from public, anon, authenticated;
revoke all on function public.wow_v17_daily_scope_worker_contract_ready() from public, anon, authenticated;
grant execute on function public.wow_claim_v17_daily_async_run(integer,text,text) to service_role;
grant execute on function public.wow_v17_daily_scope_worker_contract_ready() to service_role;

comment on function public.wow_v17_daily_scope_worker_contract_ready() is
'Database migration marker only; caller must separately verify live compatible worker task, recent successful claim probe and matching deployed SHA. can_execute=false.';

comment on function public.wow_claim_v17_daily_async_run(integer,text,text) is
'One-argument legacy callers use default LEGACY_V1 and can claim unscoped jobs only. PROP_SCOPE_V1 workers must supply exact 40-character deployed SHA and may claim scoped/unscoped jobs. Claim receipt persists contract and SHA. can_execute=false.';

notify pgrst, 'reload schema';

              and run_status = 'COMPLETED'
        ),
        'legacy_unscoped_continuity_verified',
        exists (
            select 1
            from public.wow_v17_daily_async_runs
            where coalesce(request_payload->'prop_scope','null'::jsonb) = 'null'::jsonb
              and claimed_worker_contract = 'LEGACY_V1'
              and claimed_worker_sha is null
              and run_status = 'FAILED'
              and last_error_code = 'OWNER_LEGACY_CONTINUITY_CANARY'
        ),
        'scoped_worker_sha',
        (
            select claimed_worker_sha
            from public.wow_v17_daily_async_runs
            where coalesce(request_payload->'prop_scope','null'::jsonb) <> 'null'::jsonb
              and claimed_worker_contract = 'PROP_SCOPE_V1'
              and claimed_worker_sha ~ '^[0-9a-f]{40}

revoke all on function public.wow_claim_v17_daily_async_run(integer,text,text) from public, anon, authenticated;
revoke all on function public.wow_v17_daily_scope_worker_contract_ready() from public, anon, authenticated;
grant execute on function public.wow_claim_v17_daily_async_run(integer,text,text) to service_role;
grant execute on function public.wow_v17_daily_scope_worker_contract_ready() to service_role;

comment on function public.wow_v17_daily_scope_worker_contract_ready() is
'Database migration marker only; caller must separately verify live compatible worker task, recent successful claim probe and matching deployed SHA. can_execute=false.';

comment on function public.wow_claim_v17_daily_async_run(integer,text,text) is
'One-argument legacy callers use default LEGACY_V1 and can claim unscoped jobs only. PROP_SCOPE_V1 workers must supply exact 40-character deployed SHA and may claim scoped/unscoped jobs. Claim receipt persists contract and SHA. can_execute=false.';

notify pgrst, 'reload schema';

              and run_status = 'COMPLETED'
            order by completed_at desc nulls last, started_at desc nulls last
            limit 1
        ),
        'can_execute',false
    );
$function$;

revoke all on function public.wow_claim_v17_daily_async_run(integer,text,text) from public, anon, authenticated;
revoke all on function public.wow_v17_daily_scope_worker_contract_ready() from public, anon, authenticated;
grant execute on function public.wow_claim_v17_daily_async_run(integer,text,text) to service_role;
grant execute on function public.wow_v17_daily_scope_worker_contract_ready() to service_role;

comment on function public.wow_v17_daily_scope_worker_contract_ready() is
'Database migration marker only; caller must separately verify live compatible worker task, recent successful claim probe and matching deployed SHA. can_execute=false.';

comment on function public.wow_claim_v17_daily_async_run(integer,text,text) is
'One-argument legacy callers use default LEGACY_V1 and can claim unscoped jobs only. PROP_SCOPE_V1 workers must supply exact 40-character deployed SHA and may claim scoped/unscoped jobs. Claim receipt persists contract and SHA. can_execute=false.';

notify pgrst, 'reload schema';
