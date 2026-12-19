-- Rollback application code FIRST. Retain tables, raw objects, and immutable evidence.
-- A destructive schema removal or object deletion requires separate operator approval.
begin;
revoke insert on table public.wow_nba_training_source_bindings from service_role;
revoke insert on table public.wow_nba_source_snapshots from service_role;
commit;
