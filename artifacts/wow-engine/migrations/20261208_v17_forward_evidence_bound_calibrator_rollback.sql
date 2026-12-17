-- Rollback for 20261208_v17_forward_evidence_bound_calibrator.sql (#433).
-- Restores the 20261125 capture guard and graded view, drops the bound columns
-- and the calibrator table (the view is dropped first because it selects c.*). Bound values on captures are discarded;
-- probabilities and every other capture column are untouched.

create or replace function public.wow_v17_forward_evidence_capture_guard()
returns trigger
language plpgsql
set search_path to ''
as $function$
declare
  r public.wow_v17_forward_evidence_registrations%rowtype;
  v_keys text[];
  v_expected text[];
  v_sum double precision := 0;
  v_value double precision;
  v_key text;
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
  return new;
end;
$function$;

drop view if exists public.wow_v17_forward_evidence_graded;

alter table public.wow_v17_forward_evidence_captures
  drop constraint if exists wow_v17_forward_evidence_capture_bound_shape,
  drop column if exists calibrated_lower_bound,
  drop column if exists selected_outcome,
  drop column if exists bound_calibrator_id;

drop table if exists public.wow_v17_forward_bound_calibrators;
drop function if exists public.wow_v17_forward_bound_calibrator_guard();

create view public.wow_v17_forward_evidence_graded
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
  false as can_execute
from latest l
join public.wow_v17_forward_evidence_registrations r on r.registration_id = l.registration_id
join public.wow_v17_forward_evidence_settlements s
  on s.sport = r.sport and s.league = r.league and s.official_event_id = l.official_event_id
where s.outcome <> 'VOID'
  and l.artifact_checksum = r.artifact_checksum
  and not (r.outcome_space = 'BINARY_HOME_AWAY' and s.outcome = 'DRAW');
revoke all on table public.wow_v17_forward_evidence_graded from public, anon, authenticated;
revoke insert, update, delete, truncate, references, trigger
  on table public.wow_v17_forward_evidence_graded from service_role;
grant select on table public.wow_v17_forward_evidence_graded to service_role;
revoke all on function public.wow_v17_forward_evidence_capture_guard() from public, anon, authenticated;

