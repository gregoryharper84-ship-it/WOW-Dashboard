-- Read-only exports for scripts/nfl_prop_insert_time_evidence_research.py (#491).
-- Save each result as a JSON array under the file name given. Nothing here writes.
-- The four queries are separate on purpose: one combined query hit the
-- production statement timeout. can_execute=false.

-- 1. predictions.json. xmin is the id of the transaction that wrote the row
-- version. PostgreSQL hands these ids out in order.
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

-- 4. witnesses.json (join the two results into one array): writes to OTHER
-- tables, one per 5 minutes. Highest id with latest time is the cautious pairing.
select max(xmin::text::bigint)::text as xid, max(created_at) as created_at, 'wow_agent_audit_events' as source
from public.wow_agent_audit_events where created_at >= '2026-09-20' and created_at < '2026-12-31'
group by floor(extract(epoch from created_at) / 300) order by 2;

select max(xmin::text::bigint)::text as xid, max(created_at) as created_at, 'wow_nfl_event_predictions' as source
from public.wow_nfl_event_predictions where created_at >= '2026-09-20' and created_at < '2026-12-31'
group by floor(extract(epoch from created_at) / 300)
union all
select max(xmin::text::bigint)::text, max(created_at), 'wow_outcomes'
from public.wow_outcomes where created_at >= '2026-09-20' and created_at < '2026-12-31'
group by floor(extract(epoch from created_at) / 300) order by 2;

-- 5. games.csv: https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv
