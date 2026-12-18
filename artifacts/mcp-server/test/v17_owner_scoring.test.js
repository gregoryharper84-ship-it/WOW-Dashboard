import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {randomUUID,generateKeyPairSync,sign} from 'node:crypto';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createServer} from 'node:net';
import {fileURLToPath} from 'node:url';
import {Client} from '@modelcontextprotocol/sdk/client/index.js';
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import {OWNER_PROFILES,assertVerifiedOwner,consent,ownerConfig} from '../src/v17_consent.js';
import {oauthConfig} from '../src/v17_oauth.js';
import {V17_OPERATIONS} from '../src/v17_contract.js';
import {getV17VisibleTools} from '../src/v17_server.js';

const SCORING=['wow.evidence.read','wow.governance.read','wow.predictions.read','wow.predictions.score','wow.runtime.read'];
const SCORING_TOOLS=['getWowV17BackendHealth','getWowV17Governance','getWowV17HostContract','getWowV17DetailedEvidenceContract',
  'getWowV17Capabilities','getWowV17RundownMarketHealth','getWowV17OddsApiMarketHealth','getWowV17CompactEspnDiscovery',
  'scoreWowPickRequest','scoreWowProp','readWowV17DailySnapshotRowDetail','scoreWowV17TeamEventFromWowHost','lookupWowV17PredictionReceipts'];
const WITHHELD=['runWowV17DailySnapshot','recordWowV17Recommendations','settleWowV17Recommendations'];
const issuer='https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1';
const aud='https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
const sub=randomUUID(),client_id=randomUUID(),session_id=randomUUID();
const env={WOW_MCP_AUTH_MODE:'oauth',WOW_MCP_HEALTH_ONLY:'0',WOW_MCP_OAUTH_OWNER_PROFILE:'scoring',
  WOW_MCP_OAUTH_OWNER_SUBJECT:sub,WOW_MCP_OAUTH_OWNER_CLIENT_ID:client_id,WOW_MCP_OAUTH_ALLOWED_CLIENT_IDS:client_id,
  WOW_MCP_OAUTH_ISSUER:issuer,WOW_MCP_OAUTH_RESOURCE_URL:aud,WOW_MCP_OAUTH_SCOPES_SUPPORTED:'openid',
  WOW_MCP_SUPABASE_PUBLISHABLE_KEY:'sb_publishable_fixture',WOW_MCP_OAUTH_CALLBACK:'https://chatgpt.com/connector/oauth/test'};
const bind=(patch={})=>{const e={...env,...patch};return ownerConfig(oauthConfig(e),e);};

test('scoring profile covers scoring and reads only',()=>{
  assert.deepEqual([...OWNER_PROFILES.health],['wow.runtime.read']);
  assert.deepEqual([...OWNER_PROFILES.scoring],SCORING);
  assert.deepEqual(getV17VisibleTools({permissions:new Set(SCORING)}).map(t=>t.name),SCORING_TOOLS);
  for(const name of WITHHELD) assert.equal(SCORING.includes(V17_OPERATIONS[name].scope),false,name);
});
test('health stays the default and each profile needs its matching mode switch',()=>{
  const health=bind({WOW_MCP_OAUTH_OWNER_PROFILE:undefined,WOW_MCP_HEALTH_ONLY:'1'});
  assert.equal(health.profile,'health');
  assert.deepEqual([...health.grants],['wow.runtime.read']);
  assert.equal(bind().profile,'scoring');
  for(const patch of [{WOW_MCP_HEALTH_ONLY:'1'},{WOW_MCP_HEALTH_ONLY:undefined},{WOW_MCP_HEALTH_ONLY:''},
    {WOW_MCP_OAUTH_OWNER_PROFILE:'health'},{WOW_MCP_OAUTH_OWNER_PROFILE:undefined},{WOW_MCP_OAUTH_OWNER_PROFILE:'admin'},
    {WOW_MCP_OAUTH_OWNER_PROFILE:'constructor'},{WOW_MCP_OAUTH_OWNER_PROFILE:'scoring,wow.daily.run'}])
    assert.throws(()=>bind(patch),/Invalid owner OAuth configuration/,JSON.stringify(patch));
});
test('verified owner must hold exactly the configured profile grants',()=>{
  const config=oauthConfig(env),binding=bind();
  const ctx=(grants,scope=['openid'])=>({subject:sub,clientId:client_id,sessionId:session_id,permissions:new Set([...grants,...scope]),
    payload:{aud,role:'authenticated',is_anonymous:false,app_metadata:{wow_permissions:grants}}});
  assert.deepEqual([...assertVerifiedOwner(ctx([...SCORING].reverse()),config,binding).permissions].sort(),SCORING);
  for(const grants of [[],['wow.runtime.read'],SCORING.slice(1),[...SCORING,'wow.daily.run'],[...SCORING.slice(1),'wow.settlements.write'],
    [...SCORING.slice(1),SCORING[1]]]) assert.throws(()=>assertVerifiedOwner(ctx(grants),config,binding),/Owner session required/,grants.join());
  assert.throws(()=>assertVerifiedOwner(ctx(SCORING,['wow.recommendations.write']),config,binding),/Owner session required/);
});
test('consent page names the access being approved and never exposes the owner id',()=>{
  const page=binding=>{let body;consent({method:'GET'},{setHeader(){},writeHead(){},end(b){body=b;}},
    new URL('https://gateway.invalid/oauth/consent?authorization_id=Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z'),binding);return body;};
  const scoring=page(bind()),health=page(bind({WOW_MCP_OAUTH_OWNER_PROFILE:'health',WOW_MCP_HEALTH_ONLY:'1'}));
  assert.match(scoring,/run WOW scoring/);
  assert.match(health,/read backend health only\?/);
  assert.equal(/run WOW scoring/.test(health),false);
  for(const body of [scoring,health]) assert.equal(body.includes(sub),false);
});
test('token hook SQL grants the same profiles as the gateway',()=>{
  const sql=readFileSync(new URL('../../wow-engine/v17/sql/20261218_v17_owner_access_profiles.sql',import.meta.url),'utf8');
  const list=name=>[...sql.match(new RegExp(name+' constant text\\[\\] := array\\[([^\\]]+)\\]'))[1].matchAll(/'([^']+)'/g)].map(m=>m[1]);
  assert.deepEqual(list('health'),[...OWNER_PROFILES.health]);
  assert.deepEqual(list('scoring'),[...OWNER_PROFILES.scoring]);
  assert.ok(sql.includes(`'${aud}'`));
  assert.equal(/security definer/i.test(sql),false);
});

test('scoring gateway exposes scoring tools, forwards the server-held key, and refuses withheld operations',{timeout:20000},async()=>{
  const probe=createServer();probe.listen(0,'127.0.0.1');await once(probe,'listening');
  const port=probe.address().port;await new Promise(r=>probe.close(r));
  const {publicKey,privateKey}=generateKeyPairSync('ec',{namedCurve:'P-256'});
  const jwk={...publicKey.export({format:'jwk'}),kid:'local',alg:'ES256'};
  const claims={sub,client_id,session_id,iss:issuer,aud,is_anonymous:false,role:'authenticated',
    exp:Math.floor(Date.now()/1000)+120,app_metadata:{wow_permissions:SCORING}};
  const token=(patch={})=>{
    const msg=[{kid:'local',alg:'ES256'},{...claims,...patch}].map(x=>Buffer.from(JSON.stringify(x)).toString('base64url')).join('.');
    return msg+'.'+sign('sha256',Buffer.from(msg),{key:privateKey,dsaEncoding:'ieee-p1363'}).toString('base64url');
  };
  // The only outbound calls allowed are the JWKS read and the one scoring request.
  const preload=`globalThis.fetch=async (url,init={})=>{
    if(String(url)==='${issuer}/.well-known/jwks.json')return Response.json({keys:[${JSON.stringify(jwk)}]});
    if(String(url)==='https://backend.invalid/score-pick-request'&&init.method==='POST'&&init.headers.Authorization==='Bearer backend-fixture')
      return Response.json({status:'MODELED_HELD',can_execute:false});
    throw Error('Unexpected outbound call '+url);
  }`;
  const child=spawn(process.execPath,['--import','data:text/javascript,'+encodeURIComponent(preload),
    fileURLToPath(new URL('../src/v17_http.js',import.meta.url))],{env:{...env,PORT:String(port),
      WOW_V17_BACKEND_URL:'https://backend.invalid',WOW_ACTION_API_KEY:'backend-fixture'}});
  const endpoint=new URL('http://127.0.0.1:'+port+'/mcp'),client=new Client({name:'owner-scoring-test',version:'1'});
  try{
    await Promise.race([once(child.stdout,'data'),once(child,'exit').then(()=>{throw Error('Startup failed')})]);
    const health=await (await fetch(new URL('/healthz',endpoint))).json();
    assert.equal(health.owner_profile,'scoring');assert.equal(health.can_execute,false);
    const metadata=await (await fetch(new URL('/.well-known/oauth-protected-resource/mcp',endpoint))).json();
    assert.deepEqual(metadata.wow_permissions_supported,SCORING);
    const transport=new StreamableHTTPClientTransport(endpoint,{requestInit:{headers:{Authorization:'Bearer '+token()}}});
    await client.connect(transport);
    assert.match(client.getInstructions(),/cannot record/i);
    assert.deepEqual((await client.listTools()).tools.map(t=>t.name),SCORING_TOOLS);
    const scored=await client.callTool({name:'scoreWowPickRequest',arguments:{rows:[]}});
    assert.notEqual(scored.isError,true);
    assert.equal(scored.structuredContent.status,'MODELED_HELD');
    assert.equal(scored.structuredContent.can_execute,false);
    assert.equal(JSON.stringify(scored).includes('backend-fixture'),false);
    const call=async(jwt,name)=>{
      const r=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json','mcp-session-id':transport.sessionId,Authorization:'Bearer '+jwt},
        body:JSON.stringify({jsonrpc:'2.0',method:'tools/call',id:9,params:{name,arguments:{}}})});
      assert.equal((await r.json()).can_execute,false);return r.status;
    };
    for(const name of WITHHELD) assert.equal(await call(token(),name),403,name);
    assert.equal(await call(token({app_metadata:{wow_permissions:['wow.runtime.read']}}),'getWowV17BackendHealth'),403);
    assert.equal(await call(token({app_metadata:{wow_permissions:[...SCORING,'wow.daily.run']}}),'scoreWowPickRequest'),403);
    assert.equal(await call(token({sub:randomUUID()}),'scoreWowPickRequest'),403);
  }finally{await client.close();child.kill();}
});
