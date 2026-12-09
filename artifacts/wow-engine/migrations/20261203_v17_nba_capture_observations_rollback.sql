-- Roll back application code FIRST. Retain immutable observation evidence.
-- A destructive schema removal requires separate operator approval.
begin;
revoke insert on table public.wow_v17_nba_capture_observations from service_role;
commit;
