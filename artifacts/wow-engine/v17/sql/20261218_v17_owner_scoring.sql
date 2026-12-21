-- Review only. Requires 20260922_v17_mcp_oauth_permission_claim.sql and
-- 20261214_v17_owner_health.sql. This file is not applied by merge.
--
-- Stage 3 scoped owner scoring authorization for the existing registered
-- ChatGPT plugin OAuth client. The same client/owner binding may hold either:
--   * restricted health-only: array['wow.runtime.read'], or
--   * owner-only scoped scoring: array['wow.runtime.read',
--       'wow.predictions.score','wow.predictions.read'].
-- Every other permission array, subject, client or audience fails closed.
-- Updating the single existing allowlist row and selecting this hook remain
-- separate, explicitly authorized production configuration actions.

begin;

create or replace function wow_private.wow_mcp_owner_scoring_hook(event jsonb)
returns jsonb
language plpgsql
stable
security invoker
set search_path = ''
as $$
declare
  c jsonb := event->'claims';
  m jsonb := coalesce(nullif(c->'app_metadata','null'::jsonb),'{}'::jsonb) - 'wow_permissions';
  audience constant text := 'https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
  health_only constant text[] := array['wow.runtime.read']::text[];
  owner_scoring constant text[] := array[
    'wow.runtime.read',
    'wow.predictions.score',
    'wow.predictions.read'
  ]::text[];
  granted text[];
begin
  if c is null then raise exception 'Missing claims'; end if;
  if c->'is_anonymous' = 'false'::jsonb
     and c->>'role' = 'authenticated'
     and nullif(c->>'session_id','') is not null
     and event->>'user_id' = c->>'sub'
     and coalesce(event->>'client_id',c->>'client_id') = c->>'client_id' then
    select p.permissions
      into granted
      from wow_private.wow_mcp_oauth_client_permissions p
     where p.enabled
       and p.client_id = c->>'client_id'
       and p.owner_subject::text = c->>'sub'
       and p.resource_audience = audience
       and (
         p.permissions = health_only
         or (
           cardinality(p.permissions) = cardinality(owner_scoring)
           and p.permissions @> owner_scoring
           and p.permissions <@ owner_scoring
         )
       );
    if granted is not null then
      c := jsonb_set(c,'{aud}',to_jsonb(audience));
      m := m || jsonb_build_object('wow_permissions', to_jsonb(granted));
    elsif c->>'aud' = audience then
      raise exception 'Owner grant unavailable';
    end if;
  elsif c->>'aud' = audience then
    raise exception 'Owner grant unavailable';
  end if;
  return jsonb_build_object('claims', jsonb_set(c,'{app_metadata}',m));
end;
$$;

revoke all on function wow_private.wow_mcp_owner_scoring_hook(jsonb) from public, anon, authenticated;
grant execute on function wow_private.wow_mcp_owner_scoring_hook(jsonb) to supabase_auth_admin;

-- Review-only activation template (not executed here; exact existing client
-- 5744184f-d830-4bcc-a0d5-98983abfb542, "WOW V17 ChatGPT"):
-- update wow_private.wow_mcp_oauth_client_permissions
--    set permissions = array[
--          'wow.runtime.read',
--          'wow.predictions.score',
--          'wow.predictions.read'
--        ]::text[],
--        updated_at = now()
--  where client_id = '5744184f-d830-4bcc-a0d5-98983abfb542';
commit;
