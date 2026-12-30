-- Extend a live Daily worker's fenced lease while its existing scorer is running.
-- A dead worker remains recoverable after the last renewed lease expires.

create or replace function public.wow_renew_v17_daily_async_run(
    p_run_id text,
    p_lease_token uuid,
    p_lease_seconds integer default 900
)
returns jsonb
language plpgsql
security definer
set search_path to ''
as $function$
declare
    changed integer := 0;
    bounded_lease integer := greatest(60, least(coalesce(p_lease_seconds,900),3600));
begin
    update public.wow_v17_daily_async_runs
    set lease_expires_at = now() + make_interval(secs => bounded_lease)
    where run_id = p_run_id
      and run_status = 'RUNNING'
      and lease_token = p_lease_token
      and lease_expires_at > now();
    get diagnostics changed = row_count;

    return jsonb_build_object(
        'status',case when changed = 1 then 'RENEWED' else 'STALE_LEASE' end,
        'run_id',p_run_id,
        'lease_seconds',case when changed = 1 then bounded_lease else null end,
        'can_execute',false
    );
end;
$function$;

revoke all on function public.wow_renew_v17_daily_async_run(text,uuid,integer) from public, anon, authenticated;
grant execute on function public.wow_renew_v17_daily_async_run(text,uuid,integer) to service_role;

comment on function public.wow_renew_v17_daily_async_run(text,uuid,integer) is
'Renews only the current RUNNING lease token. Does not permit stale workers to regain ownership; can_execute=false.';
