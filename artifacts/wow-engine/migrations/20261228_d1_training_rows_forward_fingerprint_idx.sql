-- V17 NCAAF spread-forward cache-revalidation access path (incident 1152).
--
-- Class B serving reliability only. Additive index; no grant, RLS, row, or
-- ledger change. It supports the ordered limit-1 freshness read in
-- _ncaaf_forward_source_fingerprint
-- (order by event_start_time desc, official_event_id desc) so Postgres can
-- stop after one index entry instead of sorting every matching row (57014).
-- Does not change sporting-model mathematics, fingerprint identity, TTL,
-- statement_timeout, calibration, terminal authority, or can_execute.
-- Owner approval is required before applying; build mode (concurrent vs
-- locking) is an owner decision.

create index if not exists wow_d1_training_rows_forward_fingerprint_idx
    on public.wow_d1_training_rows (
        sport,
        model_family,
        feature_schema_version,
        event_start_time desc,
        official_event_id desc
    );
