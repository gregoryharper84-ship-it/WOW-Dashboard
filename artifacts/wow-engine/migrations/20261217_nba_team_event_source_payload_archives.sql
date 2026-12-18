-- Class B | Incident #1950 / PR companion to #3200 | migration CANDIDATE.
-- Prospective immutable NBA team-event source payload archives.
-- Apply only after protected owner review. This agent does not apply it.
--
-- Purpose: persist the exact UTF-8 preimage bytes whose SHA-256 equals the
-- training row's source_payload_sha256. Archive rows are diagnostic inventory
-- only and never set replay flags. Only the raw-byte store sets
-- source_payload_raw_bytes_persisted and
-- source_payload_hash_independently_recomputable.
--
-- Does NOT certify, promote, publish, rank, or execute.
-- can_execute remains false. Historical backfill of pretip archives is forbidden.

begin;

create table if not exists public.wow_nba_team_event_source_payload_archives (
  archive_id uuid primary key default gen_random_uuid(),
  archived_at timestamptz not null,
  game_id text not null check (length(btrim(game_id)) between 1 and 128),
  sport text not null check (sport = 'NBA'),
  source_provider text not null check (length(btrim(source_provider)) between 1 and 128),
  source_endpoint text not null check (length(btrim(source_endpoint)) between 1 and 1024),
  source_retrieved_at timestamptz not null,
  source_payload_sha256 text not null check (source_payload_sha256 ~ '^[0-9a-f]{64}$'),
  payload_preimage_utf8 text not null check (length(payload_preimage_utf8) > 0),
  payload_preimage_bytes integer not null check (payload_preimage_bytes > 0),
  hash_scope text not null
    check (hash_scope = 'SPORTSDATAVERSE_CSV_ROW_CANONICAL_JSON_V1'),
  can_execute boolean not null default false check (can_execute = false),
  constraint nba_source_payload_archive_unique
    unique (game_id, source_payload_sha256),
  constraint nba_source_payload_archive_byte_count
    check (payload_preimage_bytes = octet_length(convert_to(payload_preimage_utf8, 'UTF8'))),
  constraint nba_source_payload_archive_hash_matches_bytes
    check (
      encode(
        extensions.digest(convert_to(payload_preimage_utf8, 'UTF8'), 'sha256'),
        'hex'
      ) = source_payload_sha256
    )
);

create or replace function public.wow_nba_team_event_source_payload_archives_set_archived_at()
returns trigger
language plpgsql
set search_path to ''
as $function$
begin
  -- Callers never supply archived_at. Server clock is authoritative.
  new.archived_at := pg_catalog.clock_timestamp();
  return new;
end;
$function$;

drop trigger if exists trg_wow_nba_team_event_source_payload_archives_archived_at
  on public.wow_nba_team_event_source_payload_archives;
create trigger trg_wow_nba_team_event_source_payload_archives_archived_at
  before insert on public.wow_nba_team_event_source_payload_archives
  for each row execute function public.wow_nba_team_event_source_payload_archives_set_archived_at();

alter table public.wow_nba_team_event_source_payload_archives enable row level security;

revoke all on table public.wow_nba_team_event_source_payload_archives
  from public, anon, authenticated;
revoke update, delete, truncate, references, trigger
  on table public.wow_nba_team_event_source_payload_archives from service_role;
grant select, insert on table public.wow_nba_team_event_source_payload_archives
  to service_role;

revoke all on function public.wow_nba_team_event_source_payload_archives_set_archived_at()
  from public, anon, authenticated, service_role;

commit;
