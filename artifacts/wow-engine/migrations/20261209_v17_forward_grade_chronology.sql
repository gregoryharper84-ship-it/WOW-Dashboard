-- Class C, #433 / #3103; migration candidate, NOT APPLIED.
-- Apply only through separately authorized exact-head migration release.
-- Requires 20261208_v17_forward_evidence_bound_calibrator.sql.
create view public.wow_v17_forward_evidence_grade_audit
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
  l.calibrated_lower_bound,
  case
 when l.event_start_time_utc is distinct from s.event_start_time_utc then 'START_TIME_CONFLICT'
 when l.sport is distinct from r.sport or l.league is distinct from r.league or l.model_artifact_version is distinct from r.model_artifact_version then 'IDENTITY_CONFLICT'
 when l.created_at is null or l.event_start_time_utc is null or s.event_start_time_utc is null or s.created_at is null or s.source_retrieved_at is null
   or not isfinite(l.created_at) or not isfinite(l.event_start_time_utc) or not isfinite(s.event_start_time_utc)
   or not isfinite(s.created_at) or not isfinite(s.source_retrieved_at)
   or l.created_at>=s.event_start_time_utc or s.created_at<=s.event_start_time_utc or s.source_retrieved_at<=s.event_start_time_utc then 'CHRONOLOGY_CONFLICT'
 when l.can_execute is distinct from false or l.probability_publishable is distinct from false or l.rank_eligible is distinct from false or r.can_execute is distinct from false or r.probability_publishable is distinct from false or s.can_execute is distinct from false then 'AUTHORITY_CONFLICT'
 else 'PASS' end as grade_audit_status
from latest l
join public.wow_v17_forward_evidence_registrations r on r.registration_id = l.registration_id
join public.wow_v17_forward_evidence_settlements s
  on s.sport = r.sport and s.league = r.league and s.official_event_id = l.official_event_id
where s.outcome <> 'VOID'
  and l.artifact_checksum = r.artifact_checksum
  and not (r.outcome_space = 'BINARY_HOME_AWAY' and s.outcome = 'DRAW');
revoke all on table public.wow_v17_forward_evidence_grade_audit from public, anon, authenticated, service_role;
grant select on table public.wow_v17_forward_evidence_grade_audit to service_role;
create or replace view public.wow_v17_forward_evidence_graded with (security_invoker=true) as
select registration_id, sport, league, market_family, cohort_role, outcome_space, model_family, model_artifact_version, artifact_checksum, capture_id, official_event_id, event_start_time_utc, prediction_created_at, probabilities, settlement_id, outcome, settlement_source, outcome_probability, brier, log_loss, probability_publishable, can_execute, bound_calibrator_id, selected_outcome, calibrated_lower_bound from public.wow_v17_forward_evidence_grade_audit where grade_audit_status='PASS';
revoke all on table public.wow_v17_forward_evidence_graded from public, anon, authenticated, service_role;
grant select on table public.wow_v17_forward_evidence_graded to service_role;
