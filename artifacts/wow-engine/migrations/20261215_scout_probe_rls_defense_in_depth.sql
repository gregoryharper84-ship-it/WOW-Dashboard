-- Scout and probe row-level security: defense in depth (#1280; SIRT assessment #2752).
--
-- Enables RLS on the 12 private relations that had it disabled. It does not
-- FORCE RLS, grant anything, or add a client-role policy, so every path that
-- works today keeps working:
--   * wow_scout.* and wow_probe.pre_20261204 are owned by the Scout writer
--     (production: postgres, BYPASSRLS). Owners bypass non-forced RLS.
--     Read-only SQL 2026-12-15 ~00:30Z: pg_stat_statements since 2026-10-29
--     shows postgres as the only role writing wow_scout (~1.08M write calls).
--   * wow_probe.bak_20261204_* are owned by wow_quota_owner (owner bypass).
--   * wow_probe.pre_20261204 keeps its existing ACL (wow_quota_owner
--     SELECT/INSERT/UPDATE, wow_quota_auditor SELECT) through two policies.
--     The ACL still forbids owner DELETE and auditor writes.
--   * pg_read_all_data members must be BYPASSRLS (checked below).
-- Effect: if a client role is ever granted access by mistake, it sees no rows
-- and cannot write, instead of the whole table.
-- No probability, model, terminal-reducer or execution change. can_execute=false.
-- Rollback: 20261215_scout_probe_rls_defense_in_depth_rollback.sql.
-- 2026-12-15 00:43Z: the first production apply stopped with 42501 "must be
-- owner of table bak_20261204_reservation" and rolled back in full (verified:
-- 12 relations unchanged, 0 policies, no migration recorded).

-- ALTER TABLE ... ROW LEVEL SECURITY is catalog-only but needs ACCESS EXCLUSIVE.
-- Fail fast instead of queueing Scout writes behind a long query; retry later.
set local lock_timeout = '5s';

do $pre$
declare
  v_rel text;
  v_oid oid;
  v_owner oid;
  v_bad text;
  v_rels constant text[] := array[
    'wow_scout.candidates', 'wow_scout.observations', 'wow_scout.research_runs',
    'wow_scout.candidate_history', 'wow_scout.final_boards', 'wow_scout.source_snapshots',
    'wow_scout.provider_entity_map', 'wow_scout.candidate_source_links',
    'wow_scout.storage_compaction_progress',
    'wow_probe.bak_20261204_reservation', 'wow_probe.bak_20261204_window',
    'wow_probe.pre_20261204'];
begin
  foreach v_rel in array v_rels loop
    v_oid := to_regclass(v_rel);
    if v_oid is null then
      raise exception 'SCOUT_RLS_RELATION_MISSING:%', v_rel;
    end if;
    select relowner into v_owner from pg_catalog.pg_class where oid = v_oid;
    -- Without policies, RLS cuts off every grantee except the owner. Refuse if
    -- anyone else (or PUBLIC) holds a table privilege we have not designed for.
    select string_agg(distinct coalesce(r.rolname, 'PUBLIC'), ',') into v_bad
      from pg_catalog.pg_class c
      cross join lateral pg_catalog.aclexplode(
        coalesce(c.relacl, pg_catalog.acldefault('r', c.relowner))) a
      left join pg_catalog.pg_roles r on r.oid = a.grantee
     where c.oid = v_oid
       and a.grantee <> v_owner
       and not (v_rel = 'wow_probe.pre_20261204'
                and r.rolname in ('wow_quota_owner', 'wow_quota_auditor'));
    if v_bad is not null then
      raise exception 'SCOUT_RLS_UNEXPECTED_GRANTEE:%:%', v_rel, v_bad;
    end if;
  end loop;

  if to_regrole('wow_quota_owner') is null or to_regrole('wow_quota_auditor') is null then
    raise exception 'SCOUT_RLS_QUOTA_ROLE_MISSING';
  end if;

  -- pg_read_all_data / pg_write_all_data grant access outside the table ACL.
  -- A member without BYPASSRLS would silently lose rows.
  select string_agg(r.rolname, ',' order by r.rolname) into v_bad
    from pg_catalog.pg_roles r
   where not r.rolsuper and not r.rolbypassrls
     and r.rolname !~ '^pg_'
     and (pg_catalog.pg_has_role(r.oid, 'pg_read_all_data', 'USAGE')
          or pg_catalog.pg_has_role(r.oid, 'pg_write_all_data', 'USAGE'));
  if v_bad is not null then
    raise exception 'SCOUT_RLS_NON_BYPASS_ALL_DATA_ROLE:%', v_bad;
  end if;
end
$pre$;

alter table wow_scout.candidates enable row level security;
alter table wow_scout.observations enable row level security;
alter table wow_scout.research_runs enable row level security;
alter table wow_scout.candidate_history enable row level security;
alter table wow_scout.final_boards enable row level security;
alter table wow_scout.source_snapshots enable row level security;
alter table wow_scout.provider_entity_map enable row level security;
alter table wow_scout.candidate_source_links enable row level security;
alter table wow_scout.storage_compaction_progress enable row level security;
-- The backups are owned by wow_quota_owner, and the migration role (production:
-- postgres) is a member WITH SET but NOT INHERIT, so it must act as the owner.
set local role wow_quota_owner;
alter table wow_probe.bak_20261204_reservation enable row level security;
alter table wow_probe.bak_20261204_window enable row level security;
reset role;
alter table wow_probe.pre_20261204 enable row level security;

-- Mirror the existing pre_20261204 ACL. Policies only filter rows; the ACL
-- still decides which commands each role may run.
drop policy if exists wow_probe_pre_20261204_quota_owner_all on wow_probe.pre_20261204;
create policy wow_probe_pre_20261204_quota_owner_all on wow_probe.pre_20261204
  for all to wow_quota_owner using (true) with check (true);
drop policy if exists wow_probe_pre_20261204_quota_auditor_select on wow_probe.pre_20261204;
create policy wow_probe_pre_20261204_quota_auditor_select on wow_probe.pre_20261204
  for select to wow_quota_auditor using (true);

do $post$
declare
  v_bad text;
begin
  select string_agg(n.nspname || '.' || c.relname, ',') into v_bad
    from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace
   where n.nspname in ('wow_scout', 'wow_probe')
     and c.relname in ('candidates', 'observations', 'research_runs', 'candidate_history',
                       'final_boards', 'source_snapshots', 'provider_entity_map',
                       'candidate_source_links', 'storage_compaction_progress',
                       'bak_20261204_reservation', 'bak_20261204_window', 'pre_20261204')
     and (not c.relrowsecurity or c.relforcerowsecurity);
  if v_bad is not null then
    raise exception 'SCOUT_RLS_POSTCONDITION_STATE:%', v_bad;
  end if;

  select string_agg(schemaname || '.' || tablename || ':' || policyname, ',') into v_bad
    from pg_catalog.pg_policies
   where schemaname in ('wow_scout', 'wow_probe')
     and not (schemaname = 'wow_probe' and tablename = 'pre_20261204'
              and ((policyname = 'wow_probe_pre_20261204_quota_owner_all'
                    and cmd = 'ALL' and roles = array['wow_quota_owner']::name[])
                or (policyname = 'wow_probe_pre_20261204_quota_auditor_select'
                    and cmd = 'SELECT' and roles = array['wow_quota_auditor']::name[])));
  if v_bad is not null then
    raise exception 'SCOUT_RLS_POSTCONDITION_UNEXPECTED_POLICY:%', v_bad;
  end if;
end
$post$;
