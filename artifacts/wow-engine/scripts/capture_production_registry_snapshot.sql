-- Read-only capture for data/wow_production_registry_snapshot_<date>.json
--
-- Run against the governed production project (wow-engine-validation, ref
-- iczfhsmjrrafhvcpmqhr) with a read-only role. It changes nothing.
--
-- Query 1 produces prop_registry.rows. Set artifact_rows to the sum of
-- artifact_row_count, distinct_routes to the row count, sports to the distinct
-- sport count, and publishable_rows to the rows whose probability_publishable
-- is true.
--
-- Query 2 produces the table counts.
--
-- Query 3 returns the raw team/event certification rows. The snapshot team
-- schema needs market_family and status. The table currently has 0 rows, so no
-- row transform is exercised. Add the reviewed transform before it gains rows.
--
-- This file is the exact capture: the artifact row is chosen with the same
-- lateral join and tie order used for the snapshot.

-- Query 1: prop routes
with routes as (
    select distinct sport, stat_type
    from public.wow_prop_fitted_model_artifacts
),
counts as (
    select sport, stat_type, count(*) as artifact_row_count
    from public.wow_prop_fitted_model_artifacts
    group by sport, stat_type
),
artifact as (
    select r.sport, r.stat_type, a.lifecycle_state, a.active, a.promoted,
           a.probability_publishable, a.created_at as newest_artifact_at
    from routes r
    cross join lateral (
        select x.*
        from public.wow_prop_fitted_model_artifacts x
        where x.sport = r.sport and x.stat_type = r.stat_type
        order by x.active desc, x.promoted desc, x.created_at desc
        limit 1
    ) a
),
route_status as (
    select distinct on (h.sport, h.stat_type)
           h.sport, h.stat_type, h.lifecycle_status as route_lifecycle_status,
           h.captured_at as route_status_captured_at
    from public.wow_prop_lifecycle_health_snapshots h
    where h.row_kind = 'ROUTE_STATUS'
    order by h.sport, h.stat_type, h.captured_at desc
)
select r.sport,
       r.stat_type,
       a.lifecycle_state,
       a.active,
       a.promoted,
       a.probability_publishable,
       a.newest_artifact_at,
       c.artifact_row_count,
       s.route_lifecycle_status,
       s.route_status_captured_at
from routes r
join counts c using (sport, stat_type)
left join artifact a using (sport, stat_type)
left join route_status s using (sport, stat_type)
order by r.sport, r.stat_type;

-- Query 2: totals and table counts
select 'prop_fitted_model_artifacts' as table_name,
       count(*) as row_count,
       count(distinct (sport, stat_type)) as distinct_routes,
       count(distinct sport) as sports,
       count(*) filter (where probability_publishable) as publishable_rows
from public.wow_prop_fitted_model_artifacts
union all
select 'team_event_specialist_certifications', count(*), null, null, null
from public.wow_team_event_specialist_certifications
union all
select 'prop_action_canary_receipts', count(*), null, null, null
from public.wow_prop_action_canary_receipts;

-- Query 3: team/event certification rows
select sport,
       league_scope,
       controlling_specialist,
       model_family,
       certification_status,
       probability_publishable,
       can_execute,
       certified_at
from public.wow_team_event_specialist_certifications
order by sport, certified_at desc;
