-- Rollback for 20261215_scout_probe_rls_defense_in_depth.sql (#1280).
-- Drops the two pre_20261204 policies and disables RLS on the 12 relations.
-- Grants and data are untouched (the migration changed neither).

set local lock_timeout = '5s';

drop policy if exists wow_probe_pre_20261204_quota_owner_all on wow_probe.pre_20261204;
drop policy if exists wow_probe_pre_20261204_quota_auditor_select on wow_probe.pre_20261204;

alter table wow_scout.candidates disable row level security;
alter table wow_scout.observations disable row level security;
alter table wow_scout.research_runs disable row level security;
alter table wow_scout.candidate_history disable row level security;
alter table wow_scout.final_boards disable row level security;
alter table wow_scout.source_snapshots disable row level security;
alter table wow_scout.provider_entity_map disable row level security;
alter table wow_scout.candidate_source_links disable row level security;
alter table wow_scout.storage_compaction_progress disable row level security;
set local role wow_quota_owner;  -- owner of the backups (see the migration)
alter table wow_probe.bak_20261204_reservation disable row level security;
alter table wow_probe.bak_20261204_window disable row level security;
reset role;
alter table wow_probe.pre_20261204 disable row level security;
