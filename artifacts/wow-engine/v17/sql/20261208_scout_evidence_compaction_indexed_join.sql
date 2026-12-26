-- Replace the candidate-first history join with exact indexed lookup.
-- source_snapshots has a unique (provider, sport_key, capability, payload_hash)
-- index; candidate_source_links has a (candidate_id, snapshot_id) key.
-- The 10,000-row ceiling keeps each cron invocation bounded under production
-- statement timeouts. The function remains dry-run by default.

CREATE OR REPLACE FUNCTION wow_scout.compact_market_evidence_batch(
    p_batch_size integer DEFAULT 10000,
    p_dry_run boolean DEFAULT true
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, wow_scout
SET statement_timeout = '60s'
SET lock_timeout = '2s'
AS $function$
DECLARE
    v_progress wow_scout.storage_compaction_progress%ROWTYPE;
    v_obs_scanned bigint := 0;
    v_obs_next bigint;
    v_obs_matched bigint := 0;
    v_obs_compacted bigint := 0;
    v_link_scanned bigint := 0;
    v_link_next_candidate text;
    v_link_next_snapshot text;
    v_link_matched bigint := 0;
    v_link_compacted bigint := 0;
    v_done boolean := false;
BEGIN
    IF p_dry_run IS NULL THEN
        RAISE EXCEPTION 'SCOUT_COMPACTION_DRY_RUN_REQUIRED';
    END IF;
    IF p_batch_size IS NULL OR p_batch_size < 1 OR p_batch_size > 10000 THEN
        RAISE EXCEPTION 'SCOUT_COMPACTION_BATCH_SIZE_INVALID';
    END IF;

    SELECT *
    INTO v_progress
    FROM wow_scout.storage_compaction_progress
    WHERE job_name = 'market_evidence'
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'SCOUT_COMPACTION_PROGRESS_MISSING';
    END IF;

    IF v_progress.status = 'PAUSED' THEN
        RETURN jsonb_build_object(
            'status', 'PAUSED',
            'dry_run', p_dry_run,
            'progress', to_jsonb(v_progress)
        );
    END IF;

    IF v_progress.status IN ('COMPLETE', 'COMPLETE_WITH_UNMATCHED', 'COMPLETE_WITH_DEFERRED_LINKS') THEN
        RETURN jsonb_build_object(
            'status', v_progress.status,
            'dry_run', p_dry_run,
            'progress', to_jsonb(v_progress)
        );
    END IF;

    -- An observation is compacted only when its exact candidate, provider and
    -- checksum resolve to a non-null immutable source_snapshots.payload.
    -- Unmatched rows remain byte-for-byte unchanged and are counted.
    WITH batch AS MATERIALIZED (
        SELECT
            o.observation_id,
            o.candidate_id,
            o.source_name,
            o.checksum,
            o.evidence_type,
            CASE WHEN pg_input_is_valid(o.evidence_text, 'jsonb')
                THEN o.evidence_text::jsonb END AS raw_text,
            CASE
                WHEN jsonb_typeof(o.evidence_value) = 'string' THEN
                    CASE WHEN pg_input_is_valid(o.evidence_value #>> '{}', 'jsonb')
                         THEN (o.evidence_value #>> '{}')::jsonb END
                ELSE o.evidence_value
            END AS raw_value
        FROM wow_scout.observations AS o
        WHERE o.observation_id > v_progress.last_observation_id
          AND o.evidence_type = 'MARKET_EVIDENCE'
          AND o.evidence_value IS DISTINCT FROM '{}'::jsonb
        ORDER BY o.observation_id
        LIMIT p_batch_size
        FOR UPDATE OF o
    ),
    resolved AS MATERIALIZED (
        SELECT
            b.observation_id,
            b.candidate_id,
            b.raw_value,
            s.snapshot_id,
            s.payload_hash
        FROM batch AS b
        JOIN wow_scout.candidates AS c
          ON c.candidate_id = b.candidate_id
        JOIN wow_scout.source_snapshots AS s
          ON s.provider = COALESCE(b.source_name, 'UNKNOWN')
         AND s.sport_key = c.sport_key
         AND s.capability = b.evidence_type
         AND s.payload_hash = b.checksum
         AND s.payload IS NOT NULL
        JOIN wow_scout.candidate_source_links AS l
          ON l.candidate_id = b.candidate_id
         AND l.snapshot_id = s.snapshot_id
         AND l.link_status = 'LINKED'
         AND l.link_reason = 'DIRECT_CANDIDATE_MARKET_EVIDENCE'
         AND l.prediction_authority = false
         AND l.can_execute = false
        CROSS JOIN LATERAL (
            SELECT CASE WHEN jsonb_typeof(s.payload) = 'string' THEN
                CASE WHEN pg_input_is_valid(s.payload #>> '{}', 'jsonb')
                     THEN (s.payload #>> '{}')::jsonb END
                ELSE s.payload END AS full_payload
        ) AS canonical
        WHERE jsonb_typeof(b.raw_value) = 'object'
          AND b.raw_value = canonical.full_payload
          AND b.raw_text = canonical.full_payload
          AND s.prediction_authority = false
          AND s.can_execute = false
    ),
    updated_observations AS (
        UPDATE wow_scout.observations AS o
        SET evidence_text = jsonb_build_object(
                'source_snapshot_id', r.snapshot_id,
                'payload_hash', r.payload_hash,
                'provider', COALESCE(o.source_name, 'UNKNOWN'),
                'market_key', r.raw_value -> 'market_key',
                'outcome_name', r.raw_value -> 'outcome_name',
                'description', r.raw_value -> 'description',
                'point', r.raw_value -> 'point',
                'price', r.raw_value -> 'price',
                'observed_at', COALESCE(
                    NULLIF(r.raw_value -> 'market_last_update', 'null'::jsonb),
                    NULLIF(r.raw_value -> 'bookmaker_last_update', 'null'::jsonb),
                    NULLIF(r.raw_value -> 'captured_at', 'null'::jsonb)
                )
            )::text,
            evidence_value = '{}'::jsonb
        FROM resolved AS r
        WHERE o.observation_id = r.observation_id
          AND NOT p_dry_run
        RETURNING o.observation_id
    )
    SELECT
        (SELECT count(*) FROM batch),
        (SELECT max(observation_id) FROM batch),
        (SELECT count(*) FROM resolved),
        (SELECT count(*) FROM updated_observations)
    INTO
        v_obs_scanned,
        v_obs_next,
        v_obs_matched,
        v_obs_compacted;

    -- Defer the legacy link lane entirely: do not scan or lock millions of
    -- rows solely to count records that we are not authorized to rewrite.
    -- The prior link cursor and counts remain intact.
    v_done := v_obs_scanned = 0;

    IF NOT p_dry_run THEN
        UPDATE wow_scout.storage_compaction_progress
        SET
            last_observation_id = COALESCE(v_obs_next, last_observation_id),
            last_link_candidate_id = COALESCE(v_link_next_candidate, last_link_candidate_id),
            last_link_snapshot_id = COALESCE(v_link_next_snapshot, last_link_snapshot_id),
            observations_scanned = observations_scanned + v_obs_scanned,
            observations_matched = observations_matched + v_obs_matched,
            observations_compacted = observations_compacted + v_obs_compacted,
            observations_unmatched = observations_unmatched + (v_obs_scanned - v_obs_matched),
            links_scanned = links_scanned + v_link_scanned,
            links_matched = links_matched + v_link_matched,
            links_compacted = links_compacted + v_link_compacted,
            links_unmatched = links_unmatched + (v_link_scanned - v_link_matched),
            status = CASE
                WHEN NOT v_done THEN 'RUNNING'
                WHEN (
                    v_progress.observations_unmatched + (v_obs_scanned - v_obs_matched)
                    + v_progress.links_unmatched + (v_link_scanned - v_link_matched)
                ) > 0 THEN 'COMPLETE_WITH_UNMATCHED'
                ELSE 'COMPLETE_WITH_DEFERRED_LINKS'
            END,
            started_at = COALESCE(started_at, now()),
            updated_at = now(),
            completed_at = CASE WHEN v_done THEN now() ELSE NULL END
        WHERE job_name = 'market_evidence'
        RETURNING * INTO v_progress;
    END IF;

    RETURN jsonb_build_object(
        'status', CASE
            WHEN p_dry_run THEN 'DRY_RUN'
            ELSE v_progress.status
        END,
        'dry_run', p_dry_run,
        'batch_size', p_batch_size,
        'observations_scanned', v_obs_scanned,
        'observations_matched', v_obs_matched,
        'observations_compacted', v_obs_compacted,
        'observations_unmatched', v_obs_scanned - v_obs_matched,
        'legacy_links_deferred', true,
        'links_scanned', v_link_scanned,
        'links_matched', v_link_matched,
        'links_compacted', v_link_compacted,
        'links_unmatched', v_link_scanned - v_link_matched,
        'next_observation_id', COALESCE(v_obs_next, v_progress.last_observation_id),
        'next_link_candidate_id', COALESCE(v_link_next_candidate, v_progress.last_link_candidate_id),
        'next_link_snapshot_id', COALESCE(v_link_next_snapshot, v_progress.last_link_snapshot_id),
        'progress', to_jsonb(v_progress)
    );
END;
$function$;


COMMENT ON FUNCTION wow_scout.compact_market_evidence_batch(integer, boolean) IS
'Bounded, resumable, provenance-gated compaction using indexed provider/sport/capability/checksum lookup. Maximum 10,000 rows per batch. Dry-run by default; never modifies source_snapshots.payload.';

REVOKE ALL ON FUNCTION wow_scout.compact_market_evidence_batch(integer, boolean) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION wow_scout.compact_market_evidence_batch(integer, boolean) TO postgres;
