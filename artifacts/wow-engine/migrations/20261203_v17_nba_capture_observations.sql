-- Incident #1950 | additive candidate; apply only after protected review.
-- V1 digests continue to identify content, not an observation. V2 records
-- the actual pregame observation/freeze separately even when bytes repeat.
begin;
create table public.wow_v17_nba_capture_observations (
  attestation_id uuid primary key default gen_random_uuid(),
  received_at timestamptz not null,
  sport text not null check (sport = 'NBA'),
  official_event_id text not null check (length(btrim(official_event_id)) between 1 and 128),
  event_start_time_utc timestamptz not null,
  source_snapshot_id text not null check (source_snapshot_id = 'sha256:' || source_raw_sha256),
  source_raw_sha256 text not null check (source_raw_sha256 ~ '^[0-9a-f]{64}$'),
  feature_payload_sha256 text not null check (feature_payload_sha256 ~ '^[0-9a-f]{64}$'),
  dataset_id text not null check (dataset_id ~ '^sha256:[0-9a-f]{64}$'),
  source_http_at timestamptz not null,
  source_captured_at timestamptz not null,
  feature_frozen_at timestamptz not null,
  observation_sha256 text not null unique check (observation_sha256 ~ '^[0-9a-f]{64}$'),
  attestation_policy text not null check (attestation_policy = 'SUPABASE_SERVER_CLOCK_NBA_OBSERVATION_V2'),
  can_execute boolean not null default false check (can_execute = false),
  constraint nba_capture_observation_pregame check (
    source_http_at <= source_captured_at
    and source_captured_at - source_http_at <= interval '5 minutes'
    and source_captured_at <= feature_frozen_at
    and feature_frozen_at <= received_at
    and received_at < event_start_time_utc
  )
);
create function public.wow_v17_nba_capture_observations_set_received_at()
returns trigger language plpgsql set search_path = ''
as $function$
begin
  new.received_at := pg_catalog.clock_timestamp();
  return new;
end;
$function$;
create trigger set_received_at
  before insert on public.wow_v17_nba_capture_observations
  for each row execute function public.wow_v17_nba_capture_observations_set_received_at();
alter table public.wow_v17_nba_capture_observations enable row level security;
revoke all on table public.wow_v17_nba_capture_observations from public, anon, authenticated, service_role;
grant select, insert on table public.wow_v17_nba_capture_observations to service_role;
revoke all on function public.wow_v17_nba_capture_observations_set_received_at() from public, anon, authenticated, service_role;
commit;
