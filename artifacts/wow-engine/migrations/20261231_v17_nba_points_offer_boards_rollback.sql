-- Removes the #1988 POINTS offer boards and every row in them. Export the rows first.
begin;
drop table public.wow_v17_nba_points_offer_boards;
drop function public.wow_v17_nba_points_offer_boards_guard();
commit;
