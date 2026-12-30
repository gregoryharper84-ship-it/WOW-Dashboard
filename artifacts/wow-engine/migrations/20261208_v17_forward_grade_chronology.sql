-- Class C research evidence integrity | #433 / #3060 | NOT APPLIED
-- A conflicting schedule clock cannot establish a valid pregame grade.
-- Choose the same latest capture as before, THEN exclude conflicts. Do not
-- silently substitute an earlier forecast after the outcome is known.
-- Existing immutable capture and settlement rows remain untouched.
-- Apply only after protected release acceptance and exact migration approval.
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
  and not (r.outcome_space = 'BINARY_HOME_AWAY' and s.outcome = 'DRAW')
  and l.sport = r.sport
  and l.league = r.league
  and l.model_artifact_version = r.model_artifact_version
  and l.event_start_time_utc = s.event_start_time_utc
  and l.created_at < s.event_start_time_utc
  and s.created_at > s.event_start_time_utc
  and s.source_retrieved_at > s.event_start_time_utc
  and isfinite(l.event_start_time_utc)
  and isfinite(l.created_at)
  and isfinite(s.created_at)
  and isfinite(s.source_retrieved_at)
  and r.probability_publishable is false
  and r.can_execute is false
  and l.probability_publishable is false
  and l.rank_eligible is false
  and l.can_execute is false
  and s.can_execute is false;

-- CREATE OR REPLACE preserves the view's owner and ACLs. Reassert the existing
-- least-privilege contract; no new roles or data exposure.
revoke all on table public.wow_v17_forward_evidence_graded from public, anon, authenticated;
revoke insert, update, delete, truncate, references, trigger
  on table public.wow_v17_forward_evidence_graded from service_role;
grant select on table public.wow_v17_forward_evidence_graded to service_role;
