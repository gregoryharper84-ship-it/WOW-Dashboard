-- V17 D1 training ledger: bounded read of the latest version of each event.
--
-- Class B access path only. No training row, fitted artifact, calibration,
-- bound, certification, publication or terminal authority changes.
-- can_execute=false.
--
-- wow_d1_training_rows is append-only and keeps every source version of an
-- event. Reading a family to find its latest versions meant sorting all of
-- them for each page, which exceeds the API statement timeout for tennis.
-- The index makes the version choice index-only; the view then fetches only
-- the chosen rows. rank() keeps same-instant versions together so callers can
-- still fail closed on an ambiguous latest version.

create index if not exists wow_d1_training_rows_latest_version_idx
    on public.wow_d1_training_rows (
        sport,
        model_family,
        feature_schema_version,
        official_event_id,
        created_at desc,
        training_row_id
    );

create or replace view public.wow_d1_training_rows_latest
with (security_invoker = true) as
select
    latest.sport,
    latest.model_family,
    latest.feature_schema_version,
    latest.official_event_id,
    latest.training_row_id,
    latest.created_at,
    ledger.league,
    ledger.event_start_time,
    ledger.feature_as_of,
    ledger.features,
    ledger.outcome_json,
    ledger.source_manifest,
    ledger.source_manifest_sha256
from (
    select
        sport,
        model_family,
        feature_schema_version,
        official_event_id,
        training_row_id,
        created_at,
        rank() over (
            partition by sport, model_family, feature_schema_version, official_event_id
            order by created_at desc
        ) as version_rank
    from public.wow_d1_training_rows
) latest
join public.wow_d1_training_rows ledger
    on ledger.training_row_id = latest.training_row_id
where latest.version_rank = 1;

comment on view public.wow_d1_training_rows_latest is
    'Latest stored version of each D1 training event. Same-instant versions are all returned. Read-only evidence; can_execute=false.';

revoke all on public.wow_d1_training_rows_latest from public, anon, authenticated;
revoke all on public.wow_d1_training_rows_latest from service_role;
grant select on public.wow_d1_training_rows_latest to service_role;
