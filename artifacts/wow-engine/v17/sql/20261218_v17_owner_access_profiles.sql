-- Requires 20261214_v17_owner_health.sql. No live rows are changed here.
--
-- Replaces the owner token hook so the owner's client row can hold one of two
-- fixed profiles: health (unchanged) or scoring. A row holding any other set of
-- permissions gets no WOW access. Applying this file changes no access, because
-- an existing health row still receives exactly the health grant.
--
-- The lists must match OWNER_PROFILES in artifacts/mcp-server/src/v17_consent.js.
--
-- To enable scoring, as a separate owner-approved step:
--   update wow_private.wow_mcp_oauth_client_permissions
--      set permissions = array['wow.evidence.read','wow.governance.read','wow.predictions.read',
--                              'wow.predictions.score','wow.runtime.read'], updated_at = now()
--    where client_id = '<client id>';
-- To go back, set permissions = array['wow.runtime.read'].
begin;
create or replace function wow_private.wow_mcp_owner_health_hook(event jsonb)
returns jsonb language plpgsql stable security invoker set search_path = '' as $$
declare
  c jsonb := event->'claims';
  m jsonb := coalesce(nullif(c->'app_metadata','null'::jsonb),'{}'::jsonb) - 'wow_permissions';
  audience constant text := 'https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
  health constant text[] := array['wow.runtime.read'];
  scoring constant text[] := array['wow.evidence.read','wow.governance.read','wow.predictions.read','wow.predictions.score','wow.runtime.read'];
  granted text[];
begin
  if c is null then raise exception 'Missing claims'; end if;
  if c->'is_anonymous' = 'false'::jsonb and c->>'role' = 'authenticated'
     and nullif(c->>'session_id','') is not null
     and event->>'user_id' = c->>'sub'
     and coalesce(event->>'client_id',c->>'client_id') = c->>'client_id' then
    -- Emit the constant, never the stored value. An unrecognized set stays null.
    select case
             when p.permissions = health then health
             when cardinality(p.permissions) = cardinality(scoring)
              and p.permissions @> scoring and p.permissions <@ scoring then scoring
           end
      into granted
      from wow_private.wow_mcp_oauth_client_permissions p
     where p.enabled and p.client_id = c->>'client_id' and p.owner_subject::text = c->>'sub'
       and p.resource_audience = audience;
  end if;
  if granted is not null then
    c := jsonb_set(c,'{aud}',to_jsonb(audience));
    m := m || jsonb_build_object('wow_permissions', to_jsonb(granted));
  elsif c->>'aud' = audience then
    raise exception 'Owner grant unavailable';
  end if;
  return jsonb_build_object('claims', jsonb_set(c,'{app_metadata}',m));
end;
$$;
revoke all on function wow_private.wow_mcp_owner_health_hook(jsonb) from public, anon, authenticated;
grant execute on function wow_private.wow_mcp_owner_health_hook(jsonb) to supabase_auth_admin;
commit;
