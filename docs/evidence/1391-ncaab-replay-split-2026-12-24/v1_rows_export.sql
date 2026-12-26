-- Read-only export of the frozen V1 training rows (candidate 364ee64c-4c82-4bf2-869b-c83e63f29b98).
-- Keyset pages of 2,000 rows; start with :last = '00000000-0000-0000-0000-000000000000'
-- and repeat with the last training_row_id of each page until a page returns fewer than 2,000 rows.
-- Expected total: 28,142 rows, no duplicate training_row_id.
select json_agg(row_to_json(t) order by t.training_row_id)::text j
from (
  select training_row_id, sport, league, official_event_id, event_start_time, feature_as_of,
         feature_schema_version, model_family, features, outcome_json, source_manifest,
         source_manifest_sha256, market_features_used, can_execute, created_at
  from public.wow_d1_training_rows
  where sport = 'NCAAB'
    and model_family = 'NCAAB_RESULT_FORM_LOGIT_V1'
    and feature_schema_version = 'NCAAB_TEAM_FORM_PRIOR_V1'
    and created_at <= '2026-11-25T16:30:24.176312+00:00'   -- candidate created_at
    and training_row_id > :last
  order by training_row_id
  limit 2000
) t;
