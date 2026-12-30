-- Proposed atomic persistence for WOW_NCAAF_FITTED_MODEL_V1 candidate artifacts.
-- NOT APPLIED. Owner/infra must review and apply via protected migration process.
-- Replaces the application-side two-upsert sequence with a single transactional RPC.
--
-- Depends on: ncaaf_fitted_model_registry.sql (tables + constraints).
-- Boundary rule: this RPC persists CANDIDATE/non-active/nonpromoted/nonpublishable
-- artifacts only. Caller-supplied approval labels are ignored and forced false.

create or replace function public.wow_ncaaf_persist_candidate_artifacts(
    p_model_row jsonb,
    p_calibrator_row jsonb
) returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_model_version text;
    v_calibrator_version text;
    v_model_id uuid;
    v_calibrator_id uuid;
begin
    if p_model_row is null or p_calibrator_row is null then
        return jsonb_build_object('ok', false, 'code', 'NCAAF_PERSIST_INPUT_MISSING', 'can_execute', false);
    end if;

    v_model_version := p_model_row->>'model_artifact_version';
    v_calibrator_version := p_calibrator_row->>'calibrator_version';

    if v_model_version is null or v_calibrator_version is null then
        return jsonb_build_object('ok', false, 'code', 'NCAAF_PERSIST_VERSION_MISSING', 'can_execute', false);
    end if;

    if v_model_version <> (p_calibrator_row->>'model_artifact_version') then
        return jsonb_build_object('ok', false, 'code', 'NCAAF_PERSIST_MODEL_CALIBRATOR_MISMATCH', 'can_execute', false);
    end if;

    -- Single transaction: both upserts succeed or both roll back.
    -- A conflicting version is accepted only when the existing artifact is identical.
    insert into public.wow_ncaaf_fitted_model_artifacts as existing (
        provider_identity, model_family, model_artifact_version, feature_schema_version,
        feature_transform_version, specialist_version, certification_id, lifecycle_state,
        training_dataset_hash, training_code_sha, artifact_checksum, artifact_format,
        artifact_payload, training_rows, training_seasons, validation_start_date,
        validation_end_date, validation_metrics, calibration_method, calibrator_version,
        calibration_training_n, promoted, active, probability_publishable, can_execute
    ) values (
        'WOW_NCAAF_FITTED_MODEL_V1', p_model_row->>'model_family', v_model_version,
        p_model_row->>'feature_schema_version', p_model_row->>'feature_transform_version',
        p_model_row->>'specialist_version', 'UNSET_CANDIDATE', 'CANDIDATE',
        p_model_row->>'training_dataset_hash', p_model_row->>'training_code_sha',
        p_model_row->>'artifact_checksum', p_model_row->>'artifact_format',
        p_model_row->'artifact_payload',
        (p_model_row->>'training_rows')::int,
        array(select jsonb_array_elements_text(p_model_row->'training_seasons')::integer),
        (p_model_row->>'validation_start_date')::date,
        (p_model_row->>'validation_end_date')::date,
        p_model_row->'validation_metrics', p_model_row->>'calibration_method',
        p_model_row->>'calibrator_version', (p_model_row->>'calibration_training_n')::int,
        false, false, false, false
    )
    on conflict (provider_identity, model_artifact_version) do update set
        artifact_checksum = excluded.artifact_checksum,
        artifact_payload = excluded.artifact_payload,
        validation_metrics = excluded.validation_metrics
    where existing.artifact_checksum = excluded.artifact_checksum
      and existing.artifact_payload = excluded.artifact_payload
      and existing.validation_metrics = excluded.validation_metrics
    returning existing.artifact_id into v_model_id;

    if v_model_id is null then
        raise exception 'NCAAF_PERSIST_MODEL_VERSION_CONFLICT';
    end if;

    insert into public.wow_ncaaf_calibrator_artifacts as existing (
        calibrator_version, model_artifact_version, calibration_method, training_n,
        calibration_start_date, calibration_end_date, payload, metrics,
        calibration_health_status, active, probability_publishable, can_execute
    ) values (
        v_calibrator_version, v_model_version, p_calibrator_row->>'calibration_method',
        (p_calibrator_row->>'training_n')::int,
        (p_calibrator_row->>'calibration_start_date')::date,
        (p_calibrator_row->>'calibration_end_date')::date,
        p_calibrator_row->'payload', p_calibrator_row->'metrics',
        'BLOCKED', false, false, false
    )
    on conflict (calibrator_version) do update set
        payload = excluded.payload,
        metrics = excluded.metrics
    where existing.model_artifact_version = excluded.model_artifact_version
      and existing.payload = excluded.payload
      and existing.metrics = excluded.metrics
    returning existing.calibrator_id into v_calibrator_id;

    if v_calibrator_id is null then
        raise exception 'NCAAF_PERSIST_CALIBRATOR_VERSION_CONFLICT';
    end if;

    return jsonb_build_object(
        'ok', true, 'code', 'NCAAF_CANDIDATE_ARTIFACTS_PERSISTED',
        'model_artifact_version', v_model_version,
        'calibrator_version', v_calibrator_version,
        'can_execute', false
    );
exception when others then
    return jsonb_build_object(
        'ok', false, 'code', 'NCAAF_CANDIDATE_ARTIFACT_PERSIST_FAILED',
        'detail', SQLERRM, 'can_execute', false
    );
end;
$$;

revoke all on function public.wow_ncaaf_persist_candidate_artifacts(jsonb, jsonb) from public, anon, authenticated;
grant execute on function public.wow_ncaaf_persist_candidate_artifacts(jsonb, jsonb) to service_role;
