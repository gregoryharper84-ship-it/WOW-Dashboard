-- Incident #1988 | additive; apply only after owner approval, before the code merges.
-- One row per game and odds response near tip, with every two-sided POINTS offer in it.
-- Insert-only: no role can update or delete. Licensed quotes: no client role has any access.
-- The database clock sets received_at, so nothing received at or after the official tip is stored.
begin;
create table public.wow_v17_nba_points_offer_boards (
  board_sha256 text primary key check (board_sha256 ~ '^[0-9a-f]{64}$'),
  received_at timestamptz not null,
  event_id text not null check (event_id ~ '^NBA:00[0-9]{8}$'),
  propline_event_id text not null check (length(btrim(propline_event_id)) between 1 and 32),
  official_tip timestamptz not null,
  official_tip_receipt jsonb not null check (jsonb_typeof(official_tip_receipt) = 'object'),
  source text not null check (source = 'PROPLINE_NBA_EVENT_ODDS_V1'),
  odds_sha256 text not null check (odds_sha256 ~ '^[0-9a-f]{64}$'),
  odds_bytes integer not null check (odds_bytes > 0),
  odds_fetched_at timestamptz not null,
  lineup_sha256 text not null check (lineup_sha256 ~ '^[0-9a-f]{64}$'),
  lineup_fetched_at timestamptz not null,
  offers jsonb not null check (jsonb_typeof(offers) = 'array'),
  offer_count integer not null check (offer_count > 0),
  matched_player_count integer not null check (matched_player_count >= 0),
  frozen_at timestamptz not null,
  evidence_version text not null check (evidence_version = 'NBA_POINTS_OFFER_BOARD_V1'),
  can_execute boolean not null default false check (can_execute = false),
  constraint nba_points_offer_board_pregame check (
    odds_fetched_at <= frozen_at
    and lineup_fetched_at <= frozen_at
    and frozen_at <= received_at + interval '5 seconds'
    and received_at < official_tip
  )
);
create index wow_v17_nba_points_offer_boards_event on public.wow_v17_nba_points_offer_boards (event_id, received_at);
create function public.wow_v17_nba_points_offer_boards_guard()
returns trigger language plpgsql set search_path = ''
as $function$
declare
  good integer;
  people integer;
begin
  if tg_op <> 'INSERT' then
    raise exception 'NBA_POINTS_OFFER_BOARDS_IMMUTABLE';
  end if;
  new.received_at := pg_catalog.clock_timestamp();
  if pg_catalog.jsonb_typeof(new.offers) <> 'array'
     or pg_catalog.jsonb_array_length(new.offers) <> new.offer_count then
    raise exception 'NBA_POINTS_OFFER_BOARDS_COUNT_INVALID';
  end if;
  select count(*), count(distinct o ->> 'nba_person_id') into good, people
    from pg_catalog.jsonb_array_elements(new.offers) as t(o)
    where pg_catalog.length(o ->> 'book') > 0 and pg_catalog.length(o ->> 'player') > 0
      and pg_catalog.jsonb_typeof(o -> 'line') = 'number' and (o ->> 'line')::numeric >= 0
      and pg_catalog.jsonb_typeof(o -> 'over_price') = 'number' and pg_catalog.abs((o ->> 'over_price')::numeric) >= 100
      and pg_catalog.jsonb_typeof(o -> 'under_price') = 'number' and pg_catalog.abs((o ->> 'under_price')::numeric) >= 100
      and (o ->> 'market_last_update')::timestamptz <= new.odds_fetched_at
      and case when o ->> 'identity' = 'MATCHED_STARTER'
            then coalesce(o ->> 'nba_person_id' ~ '^[1-9][0-9]{0,9}$', false)
            else o ->> 'identity' ~ '^[A-Z0-9_]{1,64}$' and o ->> 'nba_person_id' is null end;
  if good <> new.offer_count or people <> new.matched_player_count then
    raise exception 'NBA_POINTS_OFFER_BOARDS_OFFER_INVALID';
  end if;
  return new;
end;
$function$;
create trigger guard_row before insert or update or delete on public.wow_v17_nba_points_offer_boards
  for each row execute function public.wow_v17_nba_points_offer_boards_guard();
create trigger guard_truncate before truncate on public.wow_v17_nba_points_offer_boards
  for each statement execute function public.wow_v17_nba_points_offer_boards_guard();
alter table public.wow_v17_nba_points_offer_boards enable row level security;
revoke all on table public.wow_v17_nba_points_offer_boards from public, anon, authenticated, service_role;
grant select, insert on table public.wow_v17_nba_points_offer_boards to service_role;
revoke all on function public.wow_v17_nba_points_offer_boards_guard() from public, anon, authenticated, service_role;
commit;
