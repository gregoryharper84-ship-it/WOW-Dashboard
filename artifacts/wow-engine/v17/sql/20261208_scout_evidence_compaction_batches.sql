-- Bounded, provenance-gated normalization of duplicate Scout market evidence.
-- Full raw payloads remain in wow_scout.source_snapshots.payload.
-- This migration creates the batch runner only; it does not start a job or
-- rewrite historical rows. First invoke with p_dry_run=true and inspect counts.

CREATE TABLE IF NOT EXISTS wow_scout.storage_compaction_progress (
    job_name text PRIMARY KEY,
    last_observation_id bigint NOT NULL DEFAULT 0,
    last_link_candidate_id text NOT NULL DEFAULT '',
    last_link_snapshot_id text NOT NULL DEFAULT '',
    observations_scanned bigint NOT NULL DEFAULT 0,
    observations_matched bigint NOT NULL DEFAULT 0,
    observations_compacted bigint NOT NULL DEFAULT 0,
    observations_unmatched bigint NOT NULL DEFAULT 0,
    links_scanned bigint NOT NULL DEFAULT 0,
    links_matched bigint NOT NULL DEFAULT 0,
    links_compacted bigint NOT NULL DEFAULT 0,
    links_unmatched bigint NOT NULL DEFAULT 0,
    status text NOT NULL DEFAULT 'READY',
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);

INSERT INTO wow_scout.storage_compaction_progress(job_name)
VALUES ('market_evidence')
ON CONFLICT (job_name) DO NOTHING;

COMMENT ON TABLE wow_scout.storage_compaction_progress IS
'Progress receipt for bounded Scout market-evidence normalization. Does not store source evidence.';

CREATE OR REPLACE FUNCTION wow_scout.compact_market_evidence_batch(
    p_batch_size integer DEFAULT 10000,
    p_dry_run boolean DEFAULT true
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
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
    IF p_batch_size IS NULL OR p_batch_size < 1 OR p_batch_size > 50000 THEN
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

    IF v_progress.status IN ('COMPLETE', 'COMPLETE_WITH_UNMATCHED') THEN
        RETURN jsonb_build_object(
            'status', 'COMPLETE',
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
            CASE
                WHEN jsonb_typeof(o.evidence_value) = 'string'
                    THEN (o.evidence_value #>> '{}')::jsonb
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
        SELECT DISTINCT ON (b.observation_id)
            b.observation_id,
            b.candidate_id,
            b.raw_value,
            l.snapshot_id,
            s.payload_hash
        FROM batch AS b
        JOIN wow_scout.candidate_source_links AS l
          ON l.candidate_id = b.candidate_id
         AND l.link_status = 'LINKED'
         AND l.link_reason = 'DIRECT_CANDIDATE_MARKET_EVIDENCE'
         AND l.prediction_authority = false
         AND l.can_execute = false
        JOIN wow_scout.source_snapshots AS s
          ON s.snapshot_id = l.snapshot_id
         AND s.payload_hash = b.checksum
         AND s.provider = COALESCE(b.source_name, 'UNKNOWN')
         AND s.payload IS NOT NULL
        WHERE jsonb_typeof(b.raw_value) = 'object'
        ORDER BY b.observation_id, l.snapshot_id
    ),
    updated_observations AS (
        UPDATE wow_scout.observations AS o
        SET evidence_text = jsonb_build_object(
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

    -- Candidate/source link rows are relationship-only. Their provider entity
    -- details are already present in candidates and the immutable source
    -- snapshot payload. Validate both endpoints before clearing the duplicate.
    WITH link_batch AS MATERIALIZED (
        SELECT l.candidate_id, l.snapshot_id
        FROM wow_scout.candidate_source_links AS l
        WHERE (l.candidate_id, l.snapshot_id) >
              (v_progress.last_link_candidate_id, v_progress.last_link_snapshot_id)
          AND l.link_status = 'LINKED'
          AND l.link_reason = 'DIRECT_CANDIDATE_MARKET_EVIDENCE'
          AND l.prediction_authority = false
          AND l.can_execute = false
          AND l.provider_entities IS DISTINCT FROM '{}'::jsonb
        ORDER BY l.candidate_id, l.snapshot_id
        LIMIT p_batch_size
        FOR UPDATE OF l
    ),
    valid_links AS MATERIALIZED (
        SELECT b.candidate_id, b.snapshot_id
        FROM link_batch AS b
        JOIN wow_scout.candidates AS c
          ON c.candidate_id = b.candidate_id
        JOIN wow_scout.source_snapshots AS s
          ON s.snapshot_id = b.snapshot_id
         AND s.payload IS NOT NULL
    ),
    updated_links AS (
        UPDATE wow_scout.candidate_source_links AS l
        SET provider_entities = '{}'::jsonb
        FROM valid_links AS v
        WHERE l.candidate_id = v.candidate_id
          AND l.snapshot_id = v.snapshot_id
          AND NOT p_dry_run
        RETURNING l.candidate_id, l.snapshot_id
    )
    SELECT
        (SELECT count(*) FROM link_batch),
        (SELECT candidate_id FROM link_batch ORDER BY candidate_id DESC, snapshot_id DESC LIMIT 1),
        (SELECT snapshot_id FROM link_batch ORDER BY candidate_id DESC, snapshot_id DESC LIMIT 1),
        (SELECT count(*) FROM valid_links),
        (SELECT count(*) FROM updated_links)
    INTO
        v_link_scanned,
        v_link_next_candidate,
        v_link_next_snapshot,
        v_link_matched,
        v_link_compacted;

    v_done := v_obs_scanned = 0 AND v_link_scanned = 0;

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
                ELSE 'COMPLETE'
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
'Bounded, resumable, provenance-gated compaction. Dry-run by default. Never deletes or modifies source_snapshots.payload.';

REVOKE ALL ON TABLE wow_scout.storage_compaction_progress FROM PUBLIC;
REVOKE ALL ON FUNCTION wow_scout.compact_market_evidence_batch(integer, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION wow_scout.compact_market_evidence_batch(integer, boolean) TO postgres;
