-- #2663: Class B NCAAF spread-forward identity-read reliability.
-- This narrow partial index avoids indexing the other sports' training rows.
-- The view pins literal predicates so even a prepared generic PostgREST plan
-- can prove the partial predicate; no new model input or evidence authority.
-- Apply through the authorized database release process BEFORE the reader
-- deploy; check disk headroom and bounded lock/build cost in the release window.
-- No training data, probabilities, calibration, publication, RLS or execution
-- authority changes. can_execute=false.
create index if not exists wow_d1_training_rows_ncaaf_spread_fingerprint_idx
    on public.wow_d1_training_rows (event_start_time desc, official_event_id desc)
    where sport = 'NCAAF'
      and model_family = 'NCAAF_DYNAMIC_TEAM_STATE_LOGIT_V2'
      and feature_schema_version = 'NCAAF_DYNAMIC_TEAM_STATE_FEATURES_V2';

create or replace view public.wow_ncaaf_spread_forward_feature_identity
with (security_invoker = true) as
select official_event_id, event_start_time
from public.wow_d1_training_rows
where sport = 'NCAAF'
  and model_family = 'NCAAF_DYNAMIC_TEAM_STATE_LOGIT_V2'
  and feature_schema_version = 'NCAAF_DYNAMIC_TEAM_STATE_FEATURES_V2';

revoke all on public.wow_ncaaf_spread_forward_feature_identity from public, anon, authenticated, service_role;
grant select on public.wow_ncaaf_spread_forward_feature_identity to service_role;
