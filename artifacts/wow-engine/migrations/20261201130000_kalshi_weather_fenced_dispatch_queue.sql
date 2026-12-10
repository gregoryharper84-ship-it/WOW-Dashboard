-- Durable, single-writer Kalshi Weather dispatch queue with database fencing.
-- The queue only authorizes bounded shadow evidence collection. No probability
-- publication, model promotion, or trade execution authority is introduced.

create sequence if not exists public.wow_kalshi_weather_dispatch_fencing_token_seq;

create table if not exists public.wow_kalshi_weather_collection_dispatch_queue (
  id bigint generated always as identity primary key,
  scheduled_slot timestamptz not null unique,
  status text not null default 'PENDING'
    check (status in ('PENDING', 'CLAIMED', 'COMPLETED', 'FAILED')),
  attempts integer not null default 0 check (attempts >= 0),
  lease_owner text,
  fencing_token bigint not null default 0,
  lease_expires_at timestamptz,
  created_at timestamptz not null default clock_timestamp(),
  claimed_at timestamptz,
  completed_at timestamptz,
  last_error_code text,
  result jsonb,
  can_execute boolean not null default false,
  constraint wow_kalshi_weather_dispatch_execute_false check (can_execute = false)
);

alter table public.wow_kalshi_weather_collection_dispatch_queue
  add column if not exists lease_owner text,
  add column if not exists fencing_token bigint not null default 0,
  add column if not exists lease_expires_at timestamptz,
  add column if not exists can_execute boolean not null default false;

create index if not exists wow_kalshi_weather_dispatch_queue_claim_idx
  on public.wow_kalshi_weather_collection_dispatch_queue (status, scheduled_slot, id);

-- There can be only one active CLAIMED row across all replicas.
create unique index if not exists wow_kalshi_weather_dispatch_single_active_lease
  on public.wow_kalshi_weather_collection_dispatch_queue (status)
  where status = 'CLAIMED';

alter table public.wow_kalshi_weather_collection_dispatch_queue enable row level security;
revoke all privileges on table public.wow_kalshi_weather_collection_dispatch_queue
  from public, anon, authenticated, service_role;
grant select, insert, update on table public.wow_kalshi_weather_collection_dispatch_queue
  to service_role;
grant usage, select on sequence public.wow_kalshi_weather_dispatch_fencing_token_seq
  to service_role;

create or replace function public.claim_wow_kalshi_weather_collection_dispatch(
  p_worker_id text,
  p_lease_seconds integer default 900
)
returns table(
  dispatch_id bigint,
  scheduled_slot timestamptz,
  attempts integer,
  lease_owner text,
  fencing_token bigint,
  lease_expires_at timestamptz
)
language plpgsql
security invoker
set search_path to ''
as $function$
declare
  v_now timestamptz := clock_timestamp();
begin
  if nullif(btrim(p_worker_id), '') is null then
    raise exception 'DISPATCH_WORKER_ID_REQUIRED';
  end if;
  if p_lease_seconds is null or p_lease_seconds < 60 or p_lease_seconds > 3600 then
    raise exception 'DISPATCH_LEASE_SECONDS_OUT_OF_RANGE';
  end if;

  -- Serialize global lease acquisition across workers and Render replicas.
  if not pg_try_advisory_xact_lock(
    hashtextextended('wow-kalshi-weather-dispatch-queue', 0)
  ) then
    return;
  end if;

  -- Expired workers are released before another claim. Attempts are bounded.
  update public.wow_kalshi_weather_collection_dispatch_queue as q
  set status = case when q.attempts >= 3 then 'FAILED' else 'PENDING' end,
      lease_owner = null,
      lease_expires_at = null,
      completed_at = case when q.attempts >= 3 then v_now else null end,
      last_error_code = 'LEASE_EXPIRED'
  where q.status = 'CLAIMED'
    and (q.lease_expires_at is null or q.lease_expires_at <= v_now);

  if exists (
    select 1
    from public.wow_kalshi_weather_collection_dispatch_queue as active
    where active.status = 'CLAIMED'
      and active.lease_expires_at > v_now
  ) then
    return;
  end if;

  return query
  with candidate as (
    select q.id
    from public.wow_kalshi_weather_collection_dispatch_queue as q
    where q.status = 'PENDING'
      and q.attempts < 3
    order by q.scheduled_slot, q.id
    for update skip locked
    limit 1
  )
  update public.wow_kalshi_weather_collection_dispatch_queue as q
  set status = 'CLAIMED',
      lease_owner = p_worker_id,
      fencing_token = nextval('public.wow_kalshi_weather_dispatch_fencing_token_seq'),
      lease_expires_at = v_now + make_interval(secs => p_lease_seconds),
      attempts = q.attempts + 1,
      claimed_at = v_now,
      completed_at = null,
      last_error_code = null,
      result = null
  from candidate
  where q.id = candidate.id
  returning q.id, q.scheduled_slot, q.attempts, q.lease_owner, q.fencing_token, q.lease_expires_at;
end;
$function$;

create or replace function public.finish_wow_kalshi_weather_collection_dispatch(
  p_dispatch_id bigint,
  p_worker_id text,
  p_fencing_token bigint,
  p_status text,
  p_result jsonb default null,
  p_error_code text default null
)
returns boolean
language plpgsql
security invoker
set search_path to ''
as $function$
declare
  v_rows integer;
begin
  if p_status is null or p_status not in ('COMPLETED', 'PENDING', 'FAILED') then
    raise exception 'DISPATCH_STATUS_INVALID';
  end if;
  if nullif(btrim(p_worker_id), '') is null or p_fencing_token <= 0 then
    raise exception 'DISPATCH_FINISH_IDENTITY_INVALID';
  end if;

  update public.wow_kalshi_weather_collection_dispatch_queue as q
  set status = case
        when p_status = 'PENDING'
          and q.attempts >= 3
          and coalesce(p_error_code, '') <> 'MEMORY_PRESSURE'
          then 'FAILED'
        else p_status
      end,
      attempts = case
        when p_status = 'PENDING' and p_error_code = 'MEMORY_PRESSURE'
          then greatest(q.attempts - 1, 0)
        else q.attempts
      end,
      result = coalesce(p_result, q.result),
      last_error_code = p_error_code,
      lease_owner = null,
      lease_expires_at = null,
      completed_at = case
        when p_status in ('COMPLETED', 'FAILED')
          or (p_status = 'PENDING' and q.attempts >= 3 and coalesce(p_error_code, '') <> 'MEMORY_PRESSURE')
          then clock_timestamp()
        else null
      end
  where q.id = p_dispatch_id
    and q.status = 'CLAIMED'
    and q.lease_owner = p_worker_id
    and q.fencing_token = p_fencing_token
    and q.lease_expires_at > clock_timestamp();

  get diagnostics v_rows = row_count;
  return v_rows = 1;
end;
$function$;

revoke all privileges on function public.claim_wow_kalshi_weather_collection_dispatch(text, integer)
  from public, anon, authenticated;
revoke all privileges on function public.finish_wow_kalshi_weather_collection_dispatch(bigint, text, bigint, text, jsonb, text)
  from public, anon, authenticated;
grant execute on function public.claim_wow_kalshi_weather_collection_dispatch(text, integer)
  to service_role;
grant execute on function public.finish_wow_kalshi_weather_collection_dispatch(bigint, text, bigint, text, jsonb, text)
  to service_role;

comment on function public.claim_wow_kalshi_weather_collection_dispatch(text, integer) is
  'Atomically claims the single active Miami shadow dispatch and returns a globally monotonic fencing token.';
comment on function public.finish_wow_kalshi_weather_collection_dispatch(bigint, text, bigint, text, jsonb, text) is
  'Finishes only when dispatch ID, worker owner, fencing token, CLAIMED status, and unexpired lease all match.';

create or replace function public.wow_kalshi_weather_trigger_collection()
returns jsonb
language plpgsql
security invoker
set search_path to ''
as $function$
declare
  v_service_url text;
  v_cohort_key text;
  v_now timestamptz := clock_timestamp();
  v_slot timestamptz;
  v_dispatch_id bigint;
  v_request_id bigint;
begin
  select decrypted_secret
    into v_service_url
  from vault.decrypted_secrets
  where name = 'wow_kalshi_weather_service_url';

  select decrypted_secret
    into v_cohort_key
  from vault.decrypted_secrets
  where name = 'wow_kalshi_weather_cohort_key';

  if nullif(v_service_url, '') is null or nullif(v_cohort_key, '') is null then
    raise warning 'KALSHI_WEATHER_DISPATCH_BLOCKED:VAULT_CONFIGURATION_MISSING';
    return jsonb_build_object(
      'status', 'BLOCKED',
      'code', 'KALSHI_WEATHER_DISPATCH_VAULT_CONFIGURATION_MISSING',
      'probability_publishable', false,
      'can_execute', false
    );
  end if;

  if v_service_url <> 'https://wow-kalshi-weather-v2.onrender.com' then
    raise warning 'KALSHI_WEATHER_DISPATCH_BLOCKED:UNAPPROVED_RENDER_ORIGIN';
    return jsonb_build_object(
      'status', 'BLOCKED',
      'code', 'KALSHI_WEATHER_SERVICE_URL_NOT_APPROVED',
      'probability_publishable', false,
      'can_execute', false
    );
  end if;

  v_slot := date_trunc('hour', v_now)
    + make_interval(mins => (extract(minute from v_now)::integer / 30) * 30);

  insert into public.wow_kalshi_weather_collection_dispatch_queue (scheduled_slot)
  values (v_slot)
  on conflict (scheduled_slot) do nothing;

  select id
    into v_dispatch_id
  from public.wow_kalshi_weather_collection_dispatch_queue
  where scheduled_slot = v_slot;

  v_request_id := net.http_post(
    url := v_service_url || '/internal/kalshi-weather/v17/empirical-cohort/cron-run',
    headers := jsonb_build_object(
      'Accept', 'application/json',
      'Content-Type', 'application/json',
      'X-WOW-Weather-Cohort-Key', v_cohort_key
    ),
    body := '{}'::jsonb,
    timeout_milliseconds := 90000
  );

  return jsonb_build_object(
    'status', 'DISPATCH_REQUESTED',
    'dispatch_id', v_dispatch_id,
    'http_request_id', v_request_id,
    'probability_publishable', false,
    'can_execute', false
  );
end;
$function$;

revoke all privileges on function public.wow_kalshi_weather_trigger_collection()
  from public, anon, authenticated, service_role;
grant execute on function public.wow_kalshi_weather_trigger_collection()
  to postgres;

comment on function public.wow_kalshi_weather_trigger_collection() is
  'Vault-backed, exact-origin authenticated trigger for the fenced shadow collection queue.';

do $$
declare
  v_job record;
begin
  for v_job in
    select jobid
    from cron.job
    where jobname in (
      'kalshi-weather-v2-shadow-read-only-wake',
      'kalshi-weather-v2-authenticated-collection-trigger'
    )
  loop
    perform cron.unschedule(v_job.jobid);
  end loop;

  perform cron.schedule(
    'kalshi-weather-v2-authenticated-collection-trigger',
    '*/30 * * * *',
    'select public.wow_kalshi_weather_trigger_collection();'
  );
end;
$$;
