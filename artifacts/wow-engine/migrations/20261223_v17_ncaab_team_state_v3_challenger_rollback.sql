-- Removes the NCAAB team-state V3 challenger seed. Refuses once any forecast has
-- been captured: graded evidence is never deleted; revert the maintenance hook instead.
begin;

do $$
begin
  if exists (select 1 from public.wow_v17_forward_evidence_captures
              where registration_id = 'b1d4e8a2-7f36-4a9c-8e15-2c6d9f0a4b73') then
    raise exception 'NCAAB_TEAM_STATE_V3_HAS_CAPTURES';
  end if;
end;
$$;

alter table public.wow_v17_forward_bound_calibrators
  disable trigger trg_wow_v17_forward_bound_calibrators_immutable;
delete from public.wow_v17_forward_bound_calibrators where bound_calibrator_id = 'NCAAB_TEAM_STATE_V3_SELECTED_WILSON_LB_V1';
alter table public.wow_v17_forward_bound_calibrators
  enable trigger trg_wow_v17_forward_bound_calibrators_immutable;
alter table public.wow_v17_forward_evidence_registrations
  disable trigger trg_wow_v17_forward_evidence_registrations_immutable;
delete from public.wow_v17_forward_evidence_registrations where registration_id = 'b1d4e8a2-7f36-4a9c-8e15-2c6d9f0a4b73';
alter table public.wow_v17_forward_evidence_registrations
  enable trigger trg_wow_v17_forward_evidence_registrations_immutable;
alter table public.wow_d1_candidate_artifacts disable trigger wow_d1_candidate_artifacts_immutable;
delete from public.wow_d1_candidate_artifacts where candidate_id = '6f0b2b57-3c0e-4c55-9d0a-5b3e7a1c2d31';
alter table public.wow_d1_candidate_artifacts enable trigger wow_d1_candidate_artifacts_immutable;

commit;
