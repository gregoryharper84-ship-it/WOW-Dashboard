import {test} from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID,generateKeyPairSync,sign} from 'node:crypto';
import {consent,ownerConfig,assertVerifiedOwner} from '../src/v17_consent.js';
import {oauthConfig,verifyOAuthAccessToken} from '../src/v17_oauth.js';
const id=randomUUID(), client=randomUUID(), aud='https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
const env={WOW_MCP_OAUTH_ISSUER:'https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1',
  WOW_MCP_OAUTH_ALLOWED_CLIENT_IDS:client, WOW_MCP_OAUTH_OWNER_SUBJECT:id,
  WOW_MCP_OAUTH_OWNER_CLIENT_ID:client, WOW_MCP_OAUTH_RESOURCE_URL:aud,
  WOW_MCP_HEALTH_ONLY:'1',WOW_MCP_OAUTH_CALLBACK:'https://chatgpt.com/connector/oauth/test',
  WOW_MCP_SUPABASE_PUBLISHABLE_KEY:'sb_publishable_test',WOW_MCP_OAUTH_SCOPES_SUPPORTED:'openid'};
const {publicKey,privateKey}=generateKeyPairSync('ec',{namedCurve:'P-256'});
const config={...oauthConfig(env),jwks:{keys:[{...publicKey.export({format:'jwk'}),kid:'fixture',alg:'ES256'}]}};
const owner=ownerConfig(config,env);
const now=Math.floor(Date.now()/1000);
const payload={iss:config.issuer,aud,sub:id,client_id:client,exp:now+300,iat:now,session_id:randomUUID(),
  role:'authenticated',is_anonymous:false,scope:'openid',app_metadata:{wow_permissions:['wow.runtime.read']}};
function jwt(fields={},key=privateKey){
  const input=[{alg:'ES256',kid:'fixture'},{...payload,...fields}].map(v=>Buffer.from(JSON.stringify(v)).toString('base64url')).join('.');
  return input+'.'+sign('sha256',Buffer.from(input),{key,dsaEncoding:'ieee-p1363'}).toString('base64url');
}
const check=async t=>assertVerifiedOwner(await verifyOAuthAccessToken(t,{...config,clockSkewSeconds:0}),config,owner);
test('only runtime read survives initial and renewed signed access tokens',async()=>{
  for(const exp of [now+300,now+600]) assert.deepEqual([...(await check(jwt({exp}))).permissions],['wow.runtime.read']);
});
for(const [name,change] of Object.entries({owner:{sub:randomUUID()},client:{client_id:randomUUID()},
  issuer:{iss:'https://other.invalid'},generic:{aud:'authenticated'},multiple:{aud:[aud,'other']},
  expired:{exp:now-1},future:{nbf:now+60},anonymous:{is_anonymous:true},role:{role:'anon'},
  missingSession:{session_id:null},missingGrant:{app_metadata:{},scope:'wow.runtime.read'},
  elevated:{scope:'wow.predictions.score'},extra:{app_metadata:{wow_permissions:['wow.runtime.read','wow.daily.run']}}
})) test('reject '+name,async()=>assert.rejects(check(jwt(change))));
test('reject missing, malformed, refresh and foreign signatures',async()=>{
  for(const t of ['', 'bad.token.value',randomUUID(),jwt({},generateKeyPairSync('ec',{namedCurve:'P-256'}).privateKey)]) await assert.rejects(check(t));
});
test('no implicit owner, full registry, wildcard callback or alternate JWKS',()=>{
  for(const e of [{WOW_MCP_OAUTH_OWNER_SUBJECT:''},{WOW_MCP_HEALTH_ONLY:'0'},{WOW_MCP_OAUTH_CALLBACK:'https://chatgpt.com/*'},{WOW_MCP_OAUTH_JWKS_URL:'https://other.invalid'}]){
    const x={...env,...e};assert.throws(()=>ownerConfig(oauthConfig(x),x));
  }
});
function page(query,method='GET'){
  const out={headers:{}};
  consent({method},{setHeader(k,v){out.headers[k]=v;},writeHead(s,h={}){out.status=s;Object.assign(out.headers,h);},end(b){out.body=b;}},
    new URL('https://gateway.invalid/oauth/consent'+query),owner);
  return out;
}
test('consent accepts the 32-character alphanumeric authorization_id that Supabase Auth issues',()=>{
  const request='Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z';
  const out=page('?authorization_id='+request);
  assert.equal(out.status,200);
  assert.match(out.headers['Content-Security-Policy'],/frame-ancestors 'none'/);
  assert.ok(out.body.includes(request));
  assert.equal(out.body.includes(id),false);
});
test('consent rejects missing, duplicate, short, injected and non-GET requests',()=>{
  const ok='Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z';
  for(const q of ['','?authorization_id=','?authorization_id=short',`?authorization_id=${ok}&authorization_id=${ok}`,
    '?authorization_id='+encodeURIComponent(ok+'")</script>'),'?authorization_id='+encodeURIComponent('../'+ok)]) assert.equal(page(q).status,400,q);
  assert.equal(page('?authorization_id='+ok,'POST').status,400);
});
