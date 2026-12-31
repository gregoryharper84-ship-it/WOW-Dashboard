-- Incident #1988 | additive; apply only after independent review and owner approval, before the code merges.
-- One row per observed lineup response and game. Insert-only: no role can update or delete.
-- The database clock sets received_at, so nothing received at or after the official tip is stored.
begin;
create table public.wow_v17_nba_confirmed_lineups (
  observation_sha256 text primary key check (observation_sha256 ~ '^[0-9a-f]{64}$'),
  received_at timestamptz not null,
  event_id text not null check (event_id ~ '^NBA:00[0-9]{8}$'),
  propline_event_id text not null check (length(btrim(propline_event_id)) between 1 and 32),
  official_tip timestamptz not null,
  official_tip_receipt jsonb not null check (jsonb_typeof(official_tip_receipt) = 'object'),
  status text not null check (status in ('CONFIRMED', 'HELD')),
  reason text not null check (reason ~ '^[A-Z0-9_]{1,64}$'),
  home_team text not null check (home_team ~ '^[A-Z]{2,4}$'),
  away_team text not null check (away_team ~ '^[A-Z]{2,4}$' and away_team <> home_team),
  home_starters jsonb not null check (jsonb_typeof(home_starters) = 'array'),
  away_starters jsonb not null check (jsonb_typeof(away_starters) = 'array'),
  starters_sha256 text check (starters_sha256 ~ '^[0-9a-f]{64}$'),
  source text not null check (source = 'PROPLINE_NBA_LINEUPS_V1'),
  source_sha256 text not null check (source_sha256 ~ '^[0-9a-f]{64}$'),
  source_bytes integer not null check (source_bytes > 0),
  source_http_date text,
  source_fetched_at timestamptz not null,
  frozen_at timestamptz not null,
  evidence_version text not null check (evidence_version = 'NBA_TEN_CONFIRMED_STARTERS_V1'),
  can_execute boolean not null default false check (can_execute = false),
  constraint nba_confirmed_lineup_pregame check (
    source_fetched_at <= frozen_at
    and frozen_at <= received_at + interval '5 seconds'
    and received_at < official_tip
  ),
  constraint nba_confirmed_lineup_complete check (
    (status = 'CONFIRMED' and reason = 'CONFIRMED' and starters_sha256 is not null)
    or (status = 'HELD' and reason <> 'CONFIRMED' and starters_sha256 is null
        and jsonb_array_length(home_starters) = 0 and jsonb_array_length(away_starters) = 0)
  )
);
create index wow_v17_nba_confirmed_lineups_event on public.wow_v17_nba_confirmed_lineups (event_id, received_at);
create function public.wow_v17_nba_confirmed_lineups_guard()
returns trigger language plpgsql set search_path = ''
as $function$
declare
  people text[];
begin
  if tg_op <> 'INSERT' then
    raise exception 'NBA_CONFIRMED_LINEUPS_IMMUTABLE';
  end if;
  new.received_at := pg_catalog.clock_timestamp();
  if new.status = 'CONFIRMED' then
    if pg_catalog.jsonb_array_length(new.home_starters) <> 5 or pg_catalog.jsonb_array_length(new.away_starters) <> 5 then
      raise exception 'NBA_CONFIRMED_LINEUPS_NOT_FIVE';
    end if;
    select pg_catalog.array_agg(distinct s ->> 'nba_person_id') into people
      from pg_catalog.jsonb_array_elements(new.home_starters || new.away_starters) as t(s)
      where s ->> 'nba_person_id' ~ '^[0-9]{1,12}$' and s ->> 'provider_player_id' = 'nba:' || (s ->> 'nba_person_id');
    if coalesce(pg_catalog.cardinality(people), 0) <> 10 then
      raise exception 'NBA_CONFIRMED_LINEUPS_IDENTITY_INVALID';
    end if;
  end if;
  return new;
end;
$function$;
create trigger guard_row before insert or update or delete on public.wow_v17_nba_confirmed_lineups
  for each row execute function public.wow_v17_nba_confirmed_lineups_guard();
create trigger guard_truncate before truncate on public.wow_v17_nba_confirmed_lineups
  for each statement execute function public.wow_v17_nba_confirmed_lineups_guard();
alter table public.wow_v17_nba_confirmed_lineups enable row level security;
revoke all on table public.wow_v17_nba_confirmed_lineups from public, anon, authenticated, service_role;
grant select, insert on table public.wow_v17_nba_confirmed_lineups to service_role;
revoke all on function public.wow_v17_nba_confirmed_lineups_guard() from public, anon, authenticated, service_role;
commit;
