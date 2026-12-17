-- Rollback companion for 20261217_nba_raw_source_bucket.sql.
-- Remove only the explicit service-role object policies. Retain the private
-- bucket and raw objects; deleting raw evidence needs separate owner approval.

begin;
drop policy if exists wow_nba_raw_service_role_insert on storage.objects;
drop policy if exists wow_nba_raw_service_role_select on storage.objects;
commit;
