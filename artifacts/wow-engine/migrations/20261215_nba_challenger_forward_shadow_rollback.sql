-- Rollback for 20261215_nba_challenger_forward_shadow.sql.
-- Drops research-only objects. Export the captures first if any exist: they
-- are append-only evidence and cannot be rebuilt.
begin;
drop view if exists public.wow_nba_ml_challenger_forward_grades;
drop table if exists public.wow_nba_ml_challenger_forward_shadow;
drop function if exists public.wow_v17_nba_ml_challenger_forward_shadow_guard();
commit;
