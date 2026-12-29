-- Review-only. Requires existing 20261218_v17_owner_scoring.sql.
-- No enablement, grants to public clients, INSERT, or UPDATE of allowlist rows.
-- Select this hook separately only after dedicated public OAuth client admission.
begin;
create or replace function wow_private.wow_v17_extension_owner_session_hook(event jsonb)
returns jsonb language plpgsql stable security invoker set search_path = '' as $$
declare
  c jsonb := event->'claims';
  m jsonb := coalesce(nullif(c->'app_metadata','null'::jsonb),'{}'::jsonb) - 'wow_permissions';
  ext_audience constant text := 'https://wow-v17-mcp-candidate-0979556.onrender.com/v1/extension';
  ext_grants constant text[] := array['wow.runtime.read','wow.daily.run','wow.predictions.read']::text[];
  granted text[];
begin
  if c is null then raise exception 'Missing claims'; end if;
  if c->'is_anonymous' = 'false'::jsonb
     and c->>'role' = 'authenticated'
     and nullif(c->>'session_id','') is not null
     and event->>'user_id' = c->>'sub'
     and coalesce(event->>'client_id',c->>'client_id') = c->>'client_id'
     and c->>'client_id' <> '5744184f-d830-4bcc-a0d5-98983abfb542' then
    select p.permissions into granted
      from wow_private.wow_mcp_oauth_client_permissions p
     where p.enabled and p.client_id = c->>'client_id'
       and p.owner_subject::text = c->>'sub'
       and p.resource_audience = ext_audience
       and cardinality(p.permissions) = cardinality(ext_grants)
       and p.permissions @> ext_grants and p.permissions <@ ext_grants;
    if granted is not null then
      c := jsonb_set(c,'{aud}',to_jsonb(ext_audience));
      m := m || jsonb_build_object('wow_permissions',to_jsonb(granted));
      return jsonb_build_object('claims',jsonb_set(c,'{app_metadata}',m));
    end if;
  end if;
  if c->>'aud' = ext_audience then raise exception 'Extension owner grant unavailable'; end if;
  -- All preexisting MCP/ordinary token handling stays exactly in existing hook.
  return wow_private.wow_mcp_owner_scoring_hook(event);
end;
$$;
revoke all on function wow_private.wow_v17_extension_owner_session_hook(jsonb) from public, anon, authenticated;
grant execute on function wow_private.wow_v17_extension_owner_session_hook(jsonb) to supabase_auth_admin;
commit;
