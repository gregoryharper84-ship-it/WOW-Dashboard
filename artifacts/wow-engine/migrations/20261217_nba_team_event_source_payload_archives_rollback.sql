-- Rollback companion for 20261217_nba_team_event_source_payload_archives.sql.
-- Retain archived evidence unless the owner explicitly authorizes destruction.

begin;
drop trigger if exists trg_wow_nba_team_event_source_payload_archives_archived_at
  on public.wow_nba_team_event_source_payload_archives;
drop function if exists public.wow_nba_team_event_source_payload_archives_set_archived_at();
drop table if exists public.wow_nba_team_event_source_payload_archives;
commit;
