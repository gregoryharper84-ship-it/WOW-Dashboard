-- Rollback for 20261207_nba_candidate_corpus_manifest_binding.sql
--
-- Removes the producer's binding columns and guards. Refuses while any artifact
-- still carries a bound corpus manifest, because dropping the column would erase
-- the only persisted expectation behind an existing candidate identity — and the
-- certification bridge would then report the candidate as unbound instead of
-- surfacing that provenance was discarded.
--
-- can_execute stays false.

begin;

do $rollback$
declare
  v_bound integer;
begin
  select count(*)
    into v_bound
    from public.wow_basketball_team_event_model_artifacts
   where ordered_corpus_manifest_sha256 is not null
      or calibrator_id is not null;

  if v_bound > 0 then
    raise exception 'BASKETBALL_ARTIFACT_CORPUS_BINDING_ROLLBACK_REFUSED'
      using detail = format('%s artifact row(s) still carry a persisted candidate binding', v_bound),
            hint = 'Rebind the affected candidates to a new artifact version before rolling back.';
  end if;
end;
$rollback$;

drop trigger if exists wow_basketball_artifact_corpus_binding_guard
  on public.wow_basketball_team_event_model_artifacts;

drop function if exists public.wow_basketball_artifact_corpus_binding_guard();

alter table public.wow_basketball_team_event_model_artifacts
  drop constraint if exists wow_basketball_artifact_calibrator_fk,
  drop constraint if exists wow_basketball_artifact_calibrator_identity_fk;

drop index if exists public.wow_basketball_calibrator_binding_identity_uq;

alter table public.wow_basketball_team_event_model_artifacts
  drop constraint if exists wow_basketball_artifact_corpus_manifest_format;

alter table public.wow_basketball_team_event_model_artifacts
  drop column if exists ordered_corpus_manifest_sha256,
  drop column if exists calibrator_id;

commit;
