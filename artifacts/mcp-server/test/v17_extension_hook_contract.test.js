import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const sql=readFileSync(new URL('../../wow-engine/v17/sql/20261220_v17_extension_owner_session.sql',import.meta.url),'utf8');
test('extension hook has distinct audience, exact grants, owner/client/session binds; no activation SQL',()=>{
 assert.match(sql,/resource_audience = ext_audience/);
 assert.match(sql,/p\.owner_subject::text = c->>'sub'/);
 assert.match(sql,/p\.client_id = c->>'client_id'/);
 assert.match(sql,/c->>'client_id' <> '5744184f-d830-4bcc-a0d5-98983abfb542'/);
 assert.match(sql,/cardinality\(p.permissions\) = cardinality\(ext_grants\)/);
 assert.match(sql,/p.permissions @> ext_grants and p.permissions <@ ext_grants/);
 assert.match(sql,/return wow_private\.wow_mcp_owner_scoring_hook\(event\)/);
 assert.match(sql,/revoke all on function .* from public, anon, authenticated/);
 assert.doesNotMatch(sql,/^\s*(?:insert|update|delete)\s/im);
});
