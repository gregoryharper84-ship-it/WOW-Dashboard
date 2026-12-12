-- Class C provenance | MTCE-CERT-REPLAY-001 candidate-binding producer gap.
--
-- Why this exists: the hardened certification bridge requires a *complete*
-- immutable candidate identity before candidate-scoped replay. Two of those
-- fields had no producer anywhere in the repository, so every real NBA
-- candidate resolved to CANDIDATE_BINDING_INCOMPLETE and certification could
-- never pass even after the bridge and replay defects were fixed:
--
--   ordered_corpus_manifest_sha256  (expected ordered-corpus fingerprint)
--   calibrator_id                   (which calibrator row the artifact was fit with)
--
-- This migration adds the two nullable columns that let the producer persist
-- them. Nullability is deliberate: NULL means "not yet bound", which the
-- producer reports as a typed HOLD. Binding is one-way — once a value is set it
-- cannot be changed, so a candidate cannot silently re-point at a different
-- corpus or calibrator.
--
-- What this does not do: no backfill, no inference, no grant, no RLS change, no
-- promotion, no probability/calibration behaviour change. Rows stay unbound
-- until a load-bearing producer proves the corpus and writes the exact digest.
-- can_execute stays false.
--
-- Rollback: 20261207_nba_candidate_corpus_manifest_binding_rollback.sql

begin;

alter table public.wow_basketball_team_event_model_artifacts
  add column if not exists calibrator_id uuid,
  add column if not exists ordered_corpus_manifest_sha256 text;

comment on column public.wow_basketball_team_event_model_artifacts.calibrator_id is
  'Immutable calibrator row the artifact was fit with. NULL = not yet bound; binding is one-way.';

comment on column public.wow_basketball_team_event_model_artifacts.ordered_corpus_manifest_sha256 is
  'Immutable expected ordered-corpus fingerprint (V17 NBA_ORDERED_CORPUS_MANIFEST_V1). NULL = not yet bound.';

-- Format guard: the producer only ever writes a lowercase 64-hex digest. An
-- malformed value must fail at the storage boundary rather than be accepted by
-- the certification gate later.
alter table public.wow_basketball_team_event_model_artifacts
  drop constraint if exists wow_basketball_artifact_corpus_manifest_format;

alter table public.wow_basketball_team_event_model_artifacts
  add constraint wow_basketball_artifact_corpus_manifest_format
  check (
    ordered_corpus_manifest_sha256 is null
    or ordered_corpus_manifest_sha256 ~ '^[0-9a-f]{64}$'
  );

-- Bind the calibrator as a composite identity, not merely by UUID.
-- The unique index is logically redundant with calibrator_id's primary key,
-- but PostgreSQL needs this exact referenced key for a same-sport/version FK.
create unique index if not exists wow_basketball_calibrator_binding_identity_uq
  on public.wow_basketball_team_event_calibrators
  (calibrator_id, sport, model_artifact_version);

alter table public.wow_basketball_team_event_model_artifacts
  drop constraint if exists wow_basketball_artifact_calibrator_fk,
  drop constraint if exists wow_basketball_artifact_calibrator_identity_fk;

alter table public.wow_basketball_team_event_model_artifacts
  add constraint wow_basketball_artifact_calibrator_identity_fk
  foreign key (calibrator_id, sport, model_artifact_version)
  references public.wow_basketball_team_event_calibrators
    (calibrator_id, sport, model_artifact_version)
  not valid;

-- Immutability guard: bound identity is append-only. A different corpus digest
-- or calibrator for the same artifact is a governance event, not an update.
create or replace function public.wow_basketball_artifact_corpus_binding_guard()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  if old.ordered_corpus_manifest_sha256 is not null
     and new.ordered_corpus_manifest_sha256 is distinct from old.ordered_corpus_manifest_sha256 then
    raise exception 'BASKETBALL_ARTIFACT_CORPUS_MANIFEST_IMMUTABLE'
      using hint = 'Create a new artifact version instead of re-pointing an existing one.';
  end if;
  if old.calibrator_id is not null
     and new.calibrator_id is distinct from old.calibrator_id then
    raise exception 'BASKETBALL_ARTIFACT_CALIBRATOR_BINDING_IMMUTABLE'
      using hint = 'Create a new artifact version instead of re-pointing an existing one.';
  end if;
  -- Artifact provenance and model identity are immutable from INSERT onward.
  -- Lifecycle fields (active/promoted/certified_at) remain independently mutable.
  if row(
       new.artifact_id, new.sport, new.model_family, new.model_artifact_version,
       new.feature_schema_version, new.artifact_format, new.artifact_payload,
       new.artifact_checksum, new.training_row_count, new.train_start_date,
       new.train_end_date, new.holdout_row_count, new.holdout_brier,
       new.holdout_log_loss, new.holdout_accuracy, new.created_at
     ) is distinct from row(
       old.artifact_id, old.sport, old.model_family, old.model_artifact_version,
       old.feature_schema_version, old.artifact_format, old.artifact_payload,
       old.artifact_checksum, old.training_row_count, old.train_start_date,
       old.train_end_date, old.holdout_row_count, old.holdout_brier,
       old.holdout_log_loss, old.holdout_accuracy, old.created_at
     ) then
    raise exception 'BASKETBALL_ARTIFACT_IDENTITY_IMMUTABLE'
      using hint = 'Insert a new artifact version; do not rewrite the original training snapshot.';
  end if;
  return new;
end;
$$;

revoke all on function public.wow_basketball_artifact_corpus_binding_guard()
  from public, anon, authenticated;

drop trigger if exists wow_basketball_artifact_corpus_binding_guard
  on public.wow_basketball_team_event_model_artifacts;

create trigger wow_basketball_artifact_corpus_binding_guard
before update on public.wow_basketball_team_event_model_artifacts
for each row execute function public.wow_basketball_artifact_corpus_binding_guard();

commit;
