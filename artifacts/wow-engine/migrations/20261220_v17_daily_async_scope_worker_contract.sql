-- Route scoped Daily queue rows only to workers that declare the matching contract.
-- Legacy workers call wow_claim_v17_daily_async_run with p_lease_seconds only;
-- the default LEGACY_V1 contract keeps them on unscoped jobs. New workers pass
-- PROP_SCOPE_V1 and can claim both scoped and unscoped rows.
--
-- The readiness RPC lets the submit route fail closed until this migration is
-- applied. No environment toggle or production setting is required.

drop function if exists public.wow_claim_v17_daily_async_run(integer);

create or replace function public.wow_claim_v17_daily_async_run(
    p_lease_seconds integer default 900,
    p_worker_contract text default 'LEGACY_V1'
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
begin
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
        return jsonb_build_object('status','EMPTY','can_execute',false);
    end if;

    update public.wow_v17_daily_async_runs
    set run_status = 'RUNNING',
        started_at = coalesce(started_at, now()),
        lease_expires_at = now() + make_interval(secs => bounded_lease),
        lease_token = token,
        attempt_count = attempt_count + 1,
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
    select jsonb_build_object('contract','PROP_SCOPE_V1','can_execute',false);
$function$;

revoke all on function public.wow_claim_v17_daily_async_run(integer,text) from public, anon, authenticated;
revoke all on function public.wow_v17_daily_scope_worker_contract_ready() from public, anon, authenticated;
grant execute on function public.wow_claim_v17_daily_async_run(integer,text) to service_role;
grant execute on function public.wow_v17_daily_scope_worker_contract_ready() to service_role;

comment on function public.wow_claim_v17_daily_async_run(integer,text) is
'Worker-contract-aware claim. Legacy V1 workers cannot claim scoped Daily jobs; PROP_SCOPE_V1 workers may claim scoped and unscoped jobs. can_execute=false.';
