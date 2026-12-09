-- Rollback for 20261208_v17_forward_bound_calibrators_nhl_ncaaf.sql (#433).
-- Removes the two seeded calibrators only while no capture references them.
-- Once captures reference them, roll back by unpinning the digests on the
-- adapters instead: the rows are inert without the pin.

do $$
begin
  if exists (select 1 from public.wow_v17_forward_evidence_captures
              where bound_calibrator_id in ('NCAAF_SELECTED_WILSON_LB_V1', 'NHL_SELECTED_WILSON_LB_V1')) then
    raise exception 'FORWARD_BOUND_CALIBRATOR_IN_USE';
  end if;
end;
$$;

alter table public.wow_v17_forward_bound_calibrators
  disable trigger trg_wow_v17_forward_bound_calibrators_immutable;
delete from public.wow_v17_forward_bound_calibrators
 where bound_calibrator_id in ('NCAAF_SELECTED_WILSON_LB_V1', 'NHL_SELECTED_WILSON_LB_V1');
alter table public.wow_v17_forward_bound_calibrators
  enable trigger trg_wow_v17_forward_bound_calibrators_immutable;
