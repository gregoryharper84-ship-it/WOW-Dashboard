-- Class B storage provisioning candidate | NOT APPLIED until owner approval.
-- Separate from the NBA raw source table migrations. No runtime or automated
-- test applies this file. It provisions the private wow-nba-raw bucket and
-- service-role object policies for raw NBA SportsDataverse schedule bytes.
--
-- Raw objects are create-only in application code and are read for replay.
-- No anon or authenticated policy is created: client roles get no bucket path.
-- Supabase service_role bypasses RLS; these policies record the allowed bucket
-- and object-key scope and do not replace application-side create-only writes.
--
-- Evidence only. This never certifies a model, sets a probability, or authorizes
-- publication, ranking or execution. can_execute=false.
-- DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true

begin;

do $$
declare
  existing_bucket record;
begin
  select id, name, public, file_size_limit, allowed_mime_types
  into existing_bucket
  from storage.buckets
  where id = 'wow-nba-raw'
  for update;

  if not found then
    insert into storage.buckets
      (id, name, public, file_size_limit, allowed_mime_types)
    values
      ('wow-nba-raw', 'wow-nba-raw', false, 33554432, array['text/csv']::text[]);
  elsif existing_bucket.name is distinct from 'wow-nba-raw'
    or existing_bucket.public is distinct from false
    or existing_bucket.file_size_limit is distinct from 33554432
    or existing_bucket.allowed_mime_types is distinct from array['text/csv']::text[]
  then
    raise exception 'NBA_RAW_SOURCE_BUCKET_CONFIG_CONFLICT';
  end if;
end
$$;

drop policy if exists wow_nba_raw_service_role_select on storage.objects;
create policy wow_nba_raw_service_role_select
  on storage.objects
  for select
  to service_role
  using (
    bucket_id = 'wow-nba-raw'
    and name ~ '^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$'
  );

drop policy if exists wow_nba_raw_service_role_insert on storage.objects;
create policy wow_nba_raw_service_role_insert
  on storage.objects
  for insert
  to service_role
  with check (
    bucket_id = 'wow-nba-raw'
    and name ~ '^nba/sportsdataverse/schedules/[1-9][0-9]*/[0-9a-f]{64}[.]csv$'
  );

commit;
