-- Class C (calibrated lower bound for forward evidence) | #433 NCAAB moneyline
-- migration candidate, NOT APPLIED. Apply only with Greg's approval of the
-- exact PR head (owner direction 2026-12-08 16:43 UTC: build as a Class C PR;
-- the merge and this migration are approved separately).
--
-- The NCAAB research candidate selected the identity calibrator, so its
-- forward captures carry no calibrated lower bound and the forward
-- certification gate fails closed (FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE).
-- This adds a frozen, registered lower-bound calibrator WITHOUT changing any
-- captured probability:
--
-- wow_v17_forward_bound_calibrators: immutable selected-side Wilson bins,
--   bound to one frozen registration and its artifact checksum. Seeded below
--   with NCAAB_SELECTED_WILSON_LB_V1 (10 equal-count bins fitted on the
--   candidate's own chronological calibration block, 2024-11-19..2025-11-10;
--   test block and forward rows untouched).
-- captures: bound_calibrator_id (caller names it), selected_outcome and
--   calibrated_lower_bound (derived here, server-side, from the registered
--   bins: nearest raw_mean, ties to the lowest bin index; never trusted from
--   the caller). Existing rows keep NULLs.
-- wow_v17_forward_evidence_graded: the three columns appended at the end.
--
-- Evidence only. probability_publishable, rank_eligible and can_execute stay
-- pinned false; nothing reads these into a terminal label. Rollback:
-- 20261208_v17_forward_evidence_bound_calibrator_rollback.sql.

create table if not exists public.wow_v17_forward_bound_calibrators (
  bound_calibrator_id text primary key check (bound_calibrator_id ~ '^[A-Z0-9_]{3,80}$'),
  created_at timestamptz not null default clock_timestamp(),
  registration_id uuid not null references public.wow_v17_forward_evidence_registrations (registration_id),
  artifact_checksum text not null check (artifact_checksum ~ '^[0-9a-f]{64}$'),
  method text not null check (method = 'SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1'),
  mapping text not null check (mapping = 'NEAREST_RAW_MEAN_V1'),
  selected_side_rule text not null check (selected_side_rule = 'HIGHER_PROBABILITY_TEAM_TIES_HOME_V1'),
  bins jsonb not null check (jsonb_typeof(bins) = 'array' and jsonb_array_length(bins) between 2 and 50),
  bins_sha256 text not null check (bins_sha256 ~ '^[0-9a-f]{64}$'),
  fit_provenance jsonb not null check (jsonb_typeof(fit_provenance) = 'object'),
  probability_publishable boolean not null default false check (probability_publishable is false),
  can_execute boolean not null default false check (can_execute is false)
);

create or replace function public.wow_v17_forward_bound_calibrator_guard()
returns trigger
language plpgsql
set search_path to ''
as $function$
declare
  r public.wow_v17_forward_evidence_registrations%rowtype;
  v_bin jsonb;
  v_index int := 0;
begin
  new.created_at := pg_catalog.clock_timestamp();
  select * into r from public.wow_v17_forward_evidence_registrations
   where registration_id = new.registration_id;
  if not found then
    raise exception 'FORWARD_BOUND_CALIBRATOR_REGISTRATION_NOT_FOUND';
  end if;
  if new.artifact_checksum is distinct from r.artifact_checksum then
    raise exception 'FORWARD_BOUND_CALIBRATOR_ARTIFACT_MISMATCH';
  end if;
  if r.outcome_space <> 'BINARY_HOME_AWAY' then
    raise exception 'FORWARD_BOUND_CALIBRATOR_OUTCOME_SPACE_UNSUPPORTED';
  end if;
  for v_bin in select e from jsonb_array_elements(new.bins) e loop
    if jsonb_typeof(v_bin -> 'bin_index') <> 'number' or (v_bin ->> 'bin_index')::int <> v_index
       or jsonb_typeof(v_bin -> 'raw_mean') <> 'number' or jsonb_typeof(v_bin -> 'wilson_lower') <> 'number'
       or not ((v_bin ->> 'raw_mean')::double precision >= 0.5 and (v_bin ->> 'raw_mean')::double precision < 1)
       or not ((v_bin ->> 'wilson_lower')::double precision > 0 and (v_bin ->> 'wilson_lower')::double precision < 1) then
      raise exception 'FORWARD_BOUND_CALIBRATOR_BIN_INVALID';
    end if;
    v_index := v_index + 1;
  end loop;
  return new;
end;
$function$;

drop trigger if exists trg_wow_v17_forward_bound_calibrator_guard
  on public.wow_v17_forward_bound_calibrators;
create trigger trg_wow_v17_forward_bound_calibrator_guard
  before insert on public.wow_v17_forward_bound_calibrators
  for each row execute function public.wow_v17_forward_bound_calibrator_guard();
drop trigger if exists trg_wow_v17_forward_bound_calibrators_immutable
  on public.wow_v17_forward_bound_calibrators;
create trigger trg_wow_v17_forward_bound_calibrators_immutable
  before update or delete on public.wow_v17_forward_bound_calibrators
  for each row execute function public.wow_reject_immutable_mutation();

alter table public.wow_v17_forward_evidence_captures
  add column if not exists bound_calibrator_id text
    references public.wow_v17_forward_bound_calibrators (bound_calibrator_id),
  add column if not exists selected_outcome text,
  add column if not exists calibrated_lower_bound double precision;

do $$
begin
  if not exists (select 1 from pg_catalog.pg_constraint
                  where conname = 'wow_v17_forward_evidence_capture_bound_shape') then
    alter table public.wow_v17_forward_evidence_captures
      add constraint wow_v17_forward_evidence_capture_bound_shape check (
        (bound_calibrator_id is null and selected_outcome is null and calibrated_lower_bound is null)
        or (bound_calibrator_id is not null and selected_outcome in ('HOME', 'AWAY')
            and calibrated_lower_bound > 0 and calibrated_lower_bound < 1));
  end if;
end;
$$;

create or replace function public.wow_v17_forward_evidence_capture_guard()
returns trigger
language plpgsql
set search_path to ''
as $function$
declare
  r public.wow_v17_forward_evidence_registrations%rowtype;
  b public.wow_v17_forward_bound_calibrators%rowtype;
  v_keys text[];
  v_expected text[];
  v_sum double precision := 0;
  v_value double precision;
  v_key text;
  v_selected double precision;
  v_lower double precision;
begin
  -- Caller-supplied time and identity are never authoritative. BEFORE INSERT
  -- runs ahead of the pregame check constraint.
  new.created_at := pg_catalog.clock_timestamp();
  select * into r from public.wow_v17_forward_evidence_registrations
   where registration_id = new.registration_id;
  if not found then
    raise exception 'FORWARD_EVIDENCE_REGISTRATION_NOT_FOUND';
  end if;
  if new.artifact_checksum is distinct from r.artifact_checksum
     or new.model_artifact_version is distinct from r.model_artifact_version then
    raise exception 'FORWARD_EVIDENCE_CAPTURE_IDENTITY_MISMATCH';
  end if;
  new.sport := r.sport;
  new.league := r.league;
  if jsonb_typeof(new.probabilities) <> 'object' then
    raise exception 'FORWARD_EVIDENCE_PROBABILITIES_INVALID';
  end if;
  select array_agg(k order by k) into v_keys from jsonb_object_keys(new.probabilities) k;
  v_expected := case r.outcome_space
    when 'BINARY_HOME_AWAY' then array['AWAY', 'HOME']
    else array['AWAY', 'DRAW', 'HOME'] end;
  if v_keys is distinct from v_expected then
    raise exception 'FORWARD_EVIDENCE_PROBABILITY_KEYS_INVALID';
  end if;
  foreach v_key in array v_keys loop
    if jsonb_typeof(new.probabilities -> v_key) <> 'number' then
      raise exception 'FORWARD_EVIDENCE_PROBABILITIES_INVALID';
    end if;
    v_value := (new.probabilities ->> v_key)::double precision;
    if not (v_value > 0 and v_value < 1) then
      raise exception 'FORWARD_EVIDENCE_PROBABILITY_DOMAIN_INVALID';
    end if;
    v_sum := v_sum + v_value;
  end loop;
  if abs(v_sum - 1) > 1e-6 then
    raise exception 'FORWARD_EVIDENCE_PROBABILITIES_NOT_NORMALIZED';
  end if;
  -- Lower bound: derived here from the registered bins, never from the caller.
  if new.bound_calibrator_id is null then
    new.selected_outcome := null;
    new.calibrated_lower_bound := null;
  else
    select * into b from public.wow_v17_forward_bound_calibrators
     where bound_calibrator_id = new.bound_calibrator_id;
    if not found then
      raise exception 'FORWARD_BOUND_CALIBRATOR_NOT_FOUND';
    end if;
    if b.registration_id is distinct from new.registration_id
       or b.artifact_checksum is distinct from r.artifact_checksum then
      raise exception 'FORWARD_BOUND_CALIBRATOR_REGISTRATION_MISMATCH';
    end if;
    if r.outcome_space <> 'BINARY_HOME_AWAY' then
      raise exception 'FORWARD_BOUND_CALIBRATOR_OUTCOME_SPACE_UNSUPPORTED';
    end if;
    if (new.probabilities ->> 'HOME')::double precision >= (new.probabilities ->> 'AWAY')::double precision then
      new.selected_outcome := 'HOME';
    else
      new.selected_outcome := 'AWAY';
    end if;
    v_selected := (new.probabilities ->> new.selected_outcome)::double precision;
    select (e ->> 'wilson_lower')::double precision into v_lower
      from jsonb_array_elements(b.bins) e
     order by abs((e ->> 'raw_mean')::double precision - v_selected), (e ->> 'bin_index')::int
     limit 1;
    if v_lower is null or not (v_lower > 0 and v_lower < 1) then
      raise exception 'FORWARD_BOUND_LOWER_DOMAIN_INVALID';
    end if;
    new.calibrated_lower_bound := v_lower;
  end if;
  return new;
end;
$function$;

create or replace view public.wow_v17_forward_evidence_graded
with (security_invoker = true) as
with latest as (
  select distinct on (c.registration_id, c.official_event_id) c.*
    from public.wow_v17_forward_evidence_captures c
   where c.created_at < c.event_start_time_utc
   order by c.registration_id, c.official_event_id, c.created_at desc, c.capture_id desc
)
select
  l.registration_id,
  r.sport,
  r.league,
  r.market_family,
  r.cohort_role,
  r.outcome_space,
  r.model_family,
  r.model_artifact_version,
  r.artifact_checksum,
  l.capture_id,
  l.official_event_id,
  l.event_start_time_utc,
  l.created_at as prediction_created_at,
  l.probabilities,
  s.settlement_id,
  s.outcome,
  s.settlement_source,
  (l.probabilities ->> s.outcome)::double precision as outcome_probability,
  case r.outcome_space
    when 'BINARY_HOME_AWAY' then
      power((l.probabilities ->> 'HOME')::double precision - (s.outcome = 'HOME')::int, 2)
    else (
      select sum(power((e.value #>> '{}')::double precision - (e.key = s.outcome)::int, 2))
        from jsonb_each(l.probabilities) e)
  end as brier,
  -ln(greatest((l.probabilities ->> s.outcome)::double precision, 1e-15)) as log_loss,
  false as probability_publishable,
  false as can_execute,
  l.bound_calibrator_id,
  l.selected_outcome,
  l.calibrated_lower_bound
from latest l
join public.wow_v17_forward_evidence_registrations r on r.registration_id = l.registration_id
join public.wow_v17_forward_evidence_settlements s
  on s.sport = r.sport and s.league = r.league and s.official_event_id = l.official_event_id
where s.outcome <> 'VOID'
  and l.artifact_checksum = r.artifact_checksum
  and not (r.outcome_space = 'BINARY_HOME_AWAY' and s.outcome = 'DRAW');

alter table public.wow_v17_forward_bound_calibrators enable row level security;
revoke all on table public.wow_v17_forward_bound_calibrators from public, anon, authenticated;
revoke insert, update, delete, truncate, references, trigger
  on table public.wow_v17_forward_bound_calibrators from service_role;
grant select on table public.wow_v17_forward_bound_calibrators to service_role;
revoke all on table public.wow_v17_forward_evidence_graded from public, anon, authenticated;
revoke insert, update, delete, truncate, references, trigger
  on table public.wow_v17_forward_evidence_graded from service_role;
grant select on table public.wow_v17_forward_evidence_graded to service_role;
revoke all on function public.wow_v17_forward_bound_calibrator_guard() from public, anon, authenticated;
revoke all on function public.wow_v17_forward_evidence_capture_guard() from public, anon, authenticated;

-- Seed the frozen NCAAB calibrator against the exact frozen registration.
-- Bins and digest equal data/forward_bound_calibrators/ncaab_selected_wilson_lb_v1.json.
insert into public.wow_v17_forward_bound_calibrators
  (bound_calibrator_id, registration_id, artifact_checksum, method, mapping, selected_side_rule,
   bins, bins_sha256, fit_provenance)
select 'NCAAB_SELECTED_WILSON_LB_V1', r.registration_id, r.artifact_checksum,
       'SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1', 'NEAREST_RAW_MEAN_V1', 'HIGHER_PROBABILITY_TEAM_TIES_HOME_V1',
       '[{"bin_index":0,"n":563,"raw_max":0.5422999169411619,"raw_mean":0.5211965152689289,"raw_min":0.5000863067530427,"wilson_lower":0.5039930731569993,"wilson_upper":0.5859791742966447,"wins":307},{"bin_index":1,"n":563,"raw_max":0.5838450925133194,"raw_mean":0.5633374962114378,"raw_min":0.5423042828132733,"wilson_lower":0.5182288046410908,"wilson_upper":0.5999700302489905,"wins":315},{"bin_index":2,"n":563,"raw_max":0.6265819491434895,"raw_mean":0.6046977491345145,"raw_min":0.583875206509298,"wilson_lower":0.5503831469566882,"wilson_upper":0.6313255096653769,"wins":333},{"bin_index":3,"n":563,"raw_max":0.6658994369840873,"raw_mean":0.6468478103430542,"raw_min":0.6266376549196574,"wilson_lower":0.60075371297476,"wilson_upper":0.6797479996748357,"wins":361},{"bin_index":4,"n":563,"raw_max":0.7080071076402437,"raw_mean":0.6864541223695622,"raw_min":0.665994421348027,"wilson_lower":0.6079860240606625,"wilson_upper":0.6866289823071519,"wins":365},{"bin_index":5,"n":563,"raw_max":0.7504747625317333,"raw_mean":0.7291302033852264,"raw_min":0.7080508296047919,"wilson_lower":0.6845272005221216,"wilson_upper":0.7582773898869887,"wins":407},{"bin_index":6,"n":563,"raw_max":0.7925225461540311,"raw_mean":0.7713757557973935,"raw_min":0.7504940786160429,"wilson_lower":0.7103096591786077,"wilson_upper":0.781891459244268,"wins":421},{"bin_index":7,"n":563,"raw_max":0.8378486963777745,"raw_mean":0.8151756185252016,"raw_min":0.7925440781633671,"wilson_lower":0.7679731985317537,"wilson_upper":0.8336059462073164,"wins":452},{"bin_index":8,"n":562,"raw_max":0.8963748320714005,"raw_mean":0.8653924963504638,"raw_min":0.8378752852716261,"wilson_lower":0.8225029164671098,"wilson_upper":0.8808743172009514,"wins":480},{"bin_index":9,"n":562,"raw_max":0.9999348689480683,"raw_mean":0.952125487366298,"raw_min":0.8965710997213467,"wilson_lower":0.9393393950348121,"wilson_upper":0.9725768174594582,"wins":539}]'::jsonb,
       '37eea309af993a1cc34f993515ceea274762f3cb94c468ab07d6490cb13bf227',
       '{"binding":{"artifact_checksum":"c86e11cf76f07deca94b6e3fe539071487d052b2e4587f2a9ce9547805b07801","candidate_calibrator_method":"IDENTITY_RAW_PROBABILITY_V1","candidate_id":"364ee64c-4c82-4bf2-869b-c83e63f29b98","cohort_role":"EVALUATION","league":"NCAAB","market_family":"OUTRIGHT_WINNER","model_artifact_version":"NCAAB_RESULT_FORM_LOGIT_V1_c5e99b10dbb4b676_b465c930454f","registration_id":"c11c3aff-0b9c-4247-9eff-48746324bec5","sport":"NCAAB"},"builder":"artifacts/wow-engine/v17/forward_bound_calibrator.py::build_ncaab","fit":{"block":"CANDIDATE_CHRONOLOGICAL_CALIBRATION_BLOCK","first_event_start":"2024-11-19T00:30:00+00:00","fit_dataset_hash":"a2c4298ebb7d6780dab301ef109bcbb0a3efaaca259a9c7f15d6daa10a4dff4a","forward_rows_used":false,"index_end_exclusive":22513,"index_start":16885,"last_event_start":"2025-11-10T17:00:00+00:00","n":5628,"registered_training_dataset_hash":"c5e99b10dbb4b676670feb3af943fa4666349fb396ec5ef344f966ec04239033","rows_total":28142,"test_block_used":false},"frozen_file":"artifacts/wow-engine/data/forward_bound_calibrators/ncaab_selected_wilson_lb_v1.json","max_bins":10,"replay_untouched_test_block":{"first_event_start":"2025-11-10T23:30:00+00:00","last_event_start":"2026-04-07T00:50:00+00:00","lower_bound_reliability_gap":0.024411351605924114,"mean_lower_bound":0.67251527834611,"n":5629,"raw_brier":0.19414882129646888,"registered_raw_brier":0.19414882129646888,"selected_hit_rate":0.6969266299520341},"wilson_z":1.959963984540054}'::jsonb
  from public.wow_v17_forward_evidence_registrations r
 where r.registration_id = 'c11c3aff-0b9c-4247-9eff-48746324bec5'
   and r.artifact_checksum = 'c86e11cf76f07deca94b6e3fe539071487d052b2e4587f2a9ce9547805b07801'
   and r.sport = 'NCAAB' and r.league = 'NCAAB' and r.market_family = 'OUTRIGHT_WINNER'
   and r.cohort_role = 'EVALUATION'
on conflict (bound_calibrator_id) do nothing;

do $$
begin
  if not exists (select 1 from public.wow_v17_forward_bound_calibrators
                  where bound_calibrator_id = 'NCAAB_SELECTED_WILSON_LB_V1'
                    and registration_id = 'c11c3aff-0b9c-4247-9eff-48746324bec5'
                    and artifact_checksum = 'c86e11cf76f07deca94b6e3fe539071487d052b2e4587f2a9ce9547805b07801'
                    and bins_sha256 = '37eea309af993a1cc34f993515ceea274762f3cb94c468ab07d6490cb13bf227') then
    raise exception 'FORWARD_BOUND_CALIBRATOR_SEED_FAILED';
  end if;
end;
$$;
