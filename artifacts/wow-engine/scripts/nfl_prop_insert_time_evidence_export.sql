-- Read-only exports for scripts/nfl_prop_insert_time_evidence_research.py (#491).
-- Save each result as a JSON array under the file name given. Nothing here writes.
-- can_execute=false.
--
-- xmin is the id of the transaction that wrote the row version, assigned at its
-- first write, not when it began. It wraps at 2^32 and says nothing about commit.
-- Here it only confirms order between rows of one client; ids are below 12 million.

-- 1. predictions.json: the collector's rows.
select p.prediction_id, p.event_id, p.player, p.stat_type, p.line, p.direction,
       p.source_snapshot_id, p.model_artifact_version, p.model_artifact_checksum,
       p.model_timestamp, p.locked_at, p.created_at, p.event_start_time,
       p.xmin::text as prediction_xid,
       s.captured_at, s.event_start_time as snapshot_event_start_time,
       s.xmin::text as snapshot_xid,
       o.actual_stat, o.void, o.settlement_timestamp, o.created_at as outcome_created_at,
       o.xmin::text as outcome_xid, p.raw_model_probability
from public.wow_predictions p
left join public.wow_prop_evidence_snapshots s using (source_snapshot_id)
left join public.wow_outcomes o using (prediction_id)
where p.sport = 'NFL'
  and p.model_provider_identity = 'WOW_PROP_FITTED_MODEL_V1'
  and p.evidence_source_kind = 'IMMUTABLE_PREGAME_SETTLED'
  and p.event_start_time < '2026-12-31'
order by p.prediction_id;

-- 2. snapshots.json: the only inputs the NFL adapter reads, plus the game ids.
select s.source_snapshot_id, s.captured_at, s.game_log, s.source_timestamps,
       (select jsonb_agg(jsonb_build_object('game_id', g ->> 'game_id', 'date', g ->> 'date',
                                            'opportunity', g -> 'opportunity') order by ord)
          from jsonb_array_elements(s.box_score_log) with ordinality t(g, ord)) as box_score_log
from public.wow_prop_evidence_snapshots s
where s.source_snapshot_id in (
    select p.source_snapshot_id from public.wow_predictions p
    where p.sport = 'NFL'
      and p.model_provider_identity = 'WOW_PROP_FITTED_MODEL_V1'
      and p.evidence_source_kind = 'IMMUTABLE_PREGAME_SETTLED'
      and p.event_start_time < '2026-12-31')
order by s.source_snapshot_id;

-- 3. artifacts.json
select stat_type, model_artifact_version, artifact_checksum, created_at, artifact_payload
from public.wow_prop_fitted_model_artifacts
where sport = 'NFL' and model_family = 'NFL_PROP_ROLLING_FITTED_V1'
order by stat_type;

-- 4. direct_receipts.json: rows the scoring call saves itself. Their lock is the
-- database default. Most come from a collector run, some from a person's request.
select p.prediction_id, p.source_snapshot_id, p.direction, p.model_artifact_checksum,
       p.model_timestamp, p.locked_at, p.created_at, p.event_start_time,
       p.xmin::text as prediction_xid, s.captured_at,
       s.event_start_time as snapshot_event_start_time, p.raw_model_probability
from public.wow_predictions p
left join public.wow_prop_evidence_snapshots s using (source_snapshot_id)
where p.sport = 'NFL'
  and p.model_provider_identity = 'WOW_PROP_FITTED_MODEL_V1'
  and p.evidence_source_kind is null
  and p.stat_type in ('ANYTIME_TD', 'PASSING_YARDS', 'RECEIVING_YARDS', 'RUSHING_YARDS')
  and p.event_start_time > '2026-09-20' and p.event_start_time < '2026-12-31'
order by p.prediction_id;

-- 5. other_requests.json (join the two results into one array): every recorded
-- score that did not come from the collector.
select s.prediction_id::text as prediction_id, s.run_id, s.source_type, s.player, s.stat_type,
       r.created_at as run_created_at, s.created_at as row_created_at,
       s.source_snapshot_id::text as source_snapshot_id
from public.wow_pick_request_row_states s
left join public.wow_pick_request_runs r using (run_id)
where s.sport ilike '%NFL%' and s.created_at < '2026-12-31'
order by s.run_id, s.row_key;

select distinct d.run_id, d.captured_at as row_created_at, 'DAILY_SCAN' as source_type,
       jsonb_path_query(d.detail, 'strict $.**.prediction_id') #>> '{}' as prediction_id
from public.wow_v17_daily_run_row_detail d
where d.lane = 'PROPS' and d.identity ->> 'sport' = 'NFL' and d.captured_at < '2026-12-31';

-- Not SQL:
-- 6. collector_jobs.json: GitHub Actions API. For each NFL job of
--    wow-v17-priority-prop-lifecycle, run by itself or called by
--    wow-v17-post-deploy-verification-orchestrator: run_id, job_id, and the
--    started_at / completed_at of its "Seed evidence" step.
-- 7. code/<path with / as __>@<commit>: every version from 2026-11-20 to
--    2026-12-30 03:05Z of ledger.py, api_prod_market.py and
--    v17/prop_universal_forward_evidence.py, plus the one live before.
-- 8. games.csv: https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv
