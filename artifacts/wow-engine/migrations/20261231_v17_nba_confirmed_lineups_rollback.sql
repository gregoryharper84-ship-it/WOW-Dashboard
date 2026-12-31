-- Removes the #1988 lineup evidence table and every row in it. Export the rows first.
begin;
drop table public.wow_v17_nba_confirmed_lineups;
drop function public.wow_v17_nba_confirmed_lineups_guard();
commit;
