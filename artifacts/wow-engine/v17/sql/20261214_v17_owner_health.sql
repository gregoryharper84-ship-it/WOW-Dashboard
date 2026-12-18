-- Review only. Requires the existing 20260922 permission table. No live rows.
begin;
alter table wow_private.wow_mcp_oauth_client_permissions
  add column if not exists owner_subject uuid;
create or replace function wow_private.wow_mcp_owner_health_hook(event jsonb)
returns jsonb language plpgsql stable security invoker set search_path = '' as $$
declare
  c jsonb := event->'claims';
  m jsonb := coalesce(nullif(c->'app_metadata','null'::jsonb),'{}'::jsonb) - 'wow_permissions';
  audience constant text := 'https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
begin
  if c is null then raise exception 'Missing claims'; end if;
  if c->'is_anonymous' = 'false'::jsonb and c->>'role' = 'authenticated'
     and nullif(c->>'session_id','') is not null
     and event->>'user_id' = c->>'sub'
     and coalesce(event->>'client_id',c->>'client_id') = c->>'client_id'
     and exists (select 1 from wow_private.wow_mcp_oauth_client_permissions p
       where p.enabled and p.client_id = c->>'client_id' and p.owner_subject::text = c->>'sub'
       and p.resource_audience = audience and p.permissions = array['wow.runtime.read']::text[]) then
    c := jsonb_set(c,'{aud}',to_jsonb(audience));
    m := m || '{"wow_permissions":["wow.runtime.read"]}'::jsonb;
  elsif c->>'aud' = audience then
    raise exception 'Owner grant unavailable';
  end if;
  return jsonb_build_object('claims', jsonb_set(c,'{app_metadata}',m));
end;
$$;
revoke all on function wow_private.wow_mcp_owner_health_hook(jsonb) from public, anon, authenticated;
grant execute on function wow_private.wow_mcp_owner_health_hook(jsonb) to supabase_auth_admin;
commit;
