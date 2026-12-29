import {test} from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID,generateKeyPairSync,sign} from 'node:crypto';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createServer as createHttpServer} from 'node:http';
import {createServer as createPortProbe} from 'node:net';
import {fileURLToPath} from 'node:url';
import {Client} from '@modelcontextprotocol/sdk/client/index.js';
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js';

const ISSUER='https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1';
const AUDIENCE='https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
const BACKEND_SECRET='fixture-backend-secret-never-returned';

async function freePort(){
  const probe=createPortProbe();
  probe.listen(0,'127.0.0.1');
  await once(probe,'listening');
  const port=probe.address().port;
  await new Promise(resolve=>probe.close(resolve));
  return port;
}

async function startBackend(){
  const calls=[];
  const server=createHttpServer(async (req,res)=>{
    const chunks=[];
    for await (const chunk of req) chunks.push(chunk);
    const raw=Buffer.concat(chunks).toString('utf8');
    const body=raw ? JSON.parse(raw) : null;
    calls.push({method:req.method,url:req.url,authorization:req.headers.authorization,body});
    if(req.headers.authorization!==`Bearer ${BACKEND_SECRET}`){
      res.writeHead(401,{'Content-Type':'application/json'});
      return res.end(JSON.stringify({detail:'unauthorized'}));
    }
    res.writeHead(200,{'Content-Type':'application/json'});
    if(req.url==='/score-pick-request'){
      return res.end(JSON.stringify({
        request_id:body.request_id,
        rows_in:1,rows_completed:1,rows_held:0,rows_rejected:0,reconciliation_pass:true,
        scoring_attempted:true,can_execute:false,
        rows:[{
          row_key:body.rows[0].row_key,
          terminal_status:'COMPLETED',
          prediction_id:'11111111-1111-4111-8111-111111111111',
          row:body.rows[0],
          can_execute:false
        }]
      }));
    }
    if(req.url==='/v17/prediction-receipts/lookup'){
      return res.end(JSON.stringify({
        request_id:body.request_id,
        rows_in:1,rows_matched:1,rows_ambiguous:0,rows_not_found:0,rows_blocked:0,rows_unresolved:0,
        reconciliation_pass:true,can_execute:false,
        rows:[{
          row_key:body.rows[0].row_key,
          status:'MATCHED',
          code:'IMMUTABLE_PREGAME_PREDICTION_MATCHED',
          match_count:1,
          matches:[{
            governed_prediction_id:'11111111-1111-4111-8111-111111111111',
            is_immutable_pregame:true,
            can_execute:false
          }],
          can_execute:false
        }]
      }));
    }
    res.end(JSON.stringify({ok:true,can_execute:false}));
  });
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  return {server,calls,port:server.address().port};
}

function fixture(patch={}){
  const {publicKey,privateKey}=generateKeyPairSync('ec',{namedCurve:'P-256'});
  const jwk={...publicKey.export({format:'jwk'}),kid:'local',alg:'ES256'};
  const client_id=patch.client_id ?? randomUUID();
  const sub=patch.sub ?? randomUUID();
  const session_id=patch.session_id ?? randomUUID();
  const claims={
    sub,client_id,session_id,iss:ISSUER,aud:AUDIENCE,is_anonymous:false,role:'authenticated',
    scope:'openid',exp:Math.floor(Date.now()/1000)+120,
    app_metadata:{wow_permissions:['wow.runtime.read','wow.predictions.score','wow.predictions.read']}
  };
  function token(overrides={}){
    const msg=[{kid:'local',alg:'ES256'},{...claims,...overrides}]
      .map(x=>Buffer.from(JSON.stringify(x)).toString('base64url')).join('.');
    return msg+'.'+sign('sha256',Buffer.from(msg),{key:privateKey,dsaEncoding:'ieee-p1363'}).toString('base64url');
  }
  return {jwk,client_id,sub,session_id,token};
}

async function launch({backendPort,fx,scoring='1'}){
  const port=await freePort();
  const preload=`(()=>{const realFetch=globalThis.fetch.bind(globalThis);globalThis.fetch=async (url,opts)=>{
    const s=String(url);
    if(s==='${ISSUER}/.well-known/jwks.json')return Response.json({keys:[${JSON.stringify(fx.jwk)}]});
    if(s.startsWith('http://127.0.0.1:${backendPort}/'))return realFetch(url,opts);
    throw Error('Unexpected outbound call: '+s);
  };})()`;
  const child=spawn(process.execPath,['--import','data:text/javascript,'+encodeURIComponent(preload),
    fileURLToPath(new URL('../src/v17_http.js',import.meta.url))],{env:{
      PORT:String(port),WOW_MCP_AUTH_MODE:'oauth',WOW_MCP_HEALTH_ONLY:'1',
      WOW_MCP_OAUTH_OWNER_SCORING:scoring,
      WOW_MCP_OAUTH_OWNER_SUBJECT:fx.sub,WOW_MCP_OAUTH_OWNER_CLIENT_ID:fx.client_id,
      WOW_MCP_OAUTH_ALLOWED_CLIENT_IDS:fx.client_id,WOW_MCP_OAUTH_ISSUER:ISSUER,
      WOW_MCP_OAUTH_RESOURCE_URL:AUDIENCE,WOW_MCP_OAUTH_SCOPES_SUPPORTED:'openid',
      WOW_MCP_SUPABASE_PUBLISHABLE_KEY:'sb_publishable_fixture',
      WOW_MCP_OAUTH_CALLBACK:'https://chatgpt.com/connector/oauth/test',
      WOW_ACTION_API_KEY:BACKEND_SECRET,WOW_V17_BACKEND_URL:`http://127.0.0.1:${backendPort}`
    }});
  await Promise.race([once(child.stdout,'data'),once(child,'exit').then(()=>{throw Error('Startup failed')})]);
  return {child,port,endpoint:new URL(`http://127.0.0.1:${port}/mcp`)};
}

const VALID_ROW={
  request_id:'stage3-owner-acceptance',
  response_mode:'COMPACT',
  rows:[{
    row_key:'nfl-passing-1',
    event_id:'NFL:2026-12-20:BUF-KC',
    event_start_time:'2026-12-20T18:00:00Z',
    sport:'NFL',
    player:'Fixture Player',
    stat_type:'PASSING_YARDS',
    line:250.5,
    direction:'MORE',
    source_type:'NORMALIZED',
    platform:'ACCEPTANCE_TEST_ONLY'
  }]
};

test('stage 3 owner scoring is authorized while restricted and forged tokens fail closed', {timeout:20000},async()=>{
  const backend=await startBackend();
  const fx=fixture();
  const {child,port,endpoint}=await launch({backendPort:backend.port,fx});
  const ownerClient=new Client({name:'owner-scoring-test',version:'1'});
  const restrictedClient=new Client({name:'restricted-health-test',version:'1'});
  let ownerTransport;
  try{
    const health=await (await fetch(`http://127.0.0.1:${port}/healthz`)).json();
    assert.equal(health.ok,true);
    assert.equal(health.health_only,true);
    assert.equal(health.owner_scoring,true);
    assert.equal(health.can_execute,false);
    assert.equal(health.terminal_authority,'V17_TERMINAL_REDUCER');
    assert.equal(health.backend_key_present,true);
    assert.equal(JSON.stringify(health).includes(BACKEND_SECRET),false);

    const metadata=await (await fetch(`http://127.0.0.1:${port}/.well-known/oauth-protected-resource/mcp`)).json();
    assert.deepEqual(metadata.wow_permissions_supported,['wow.runtime.read','wow.predictions.score','wow.predictions.read']);

    ownerTransport=new StreamableHTTPClientTransport(endpoint,{requestInit:{headers:{Authorization:'Bearer '+fx.token()}}});
    await ownerClient.connect(ownerTransport);
    assert.deepEqual((await ownerClient.listTools()).tools.map(t=>t.name),
      ['getWowV17BackendHealth','scoreWowPickRequest','lookupWowV17PredictionReceipts']);

    const scored=await ownerClient.callTool({name:'scoreWowPickRequest',arguments:VALID_ROW});
    assert.equal(scored.isError,undefined);
    assert.equal(scored.structuredContent.can_execute,false);
    assert.equal(scored.structuredContent.mcp_gateway.can_execute,false);
    assert.equal(scored.structuredContent.mcp_gateway.terminal_authority,'V17_TERMINAL_REDUCER');
    assert.equal(scored.structuredContent.rows_completed,1);
    assert.equal(JSON.stringify(scored).includes(BACKEND_SECRET),false);
    assert.equal(backend.calls.length,1);
    assert.equal(backend.calls[0].method,'POST');
    assert.equal(backend.calls[0].url,'/score-pick-request');
    assert.equal(backend.calls[0].authorization,`Bearer ${BACKEND_SECRET}`);
    assert.deepEqual(backend.calls[0].body,VALID_ROW);

    const receipt=await ownerClient.callTool({name:'lookupWowV17PredictionReceipts',arguments:{
      request_id:VALID_ROW.request_id,
      rows:[{row_key:'nfl-passing-1',event_id:VALID_ROW.rows[0].event_id,player:VALID_ROW.rows[0].player,
        stat_type:VALID_ROW.rows[0].stat_type,line:VALID_ROW.rows[0].line,direction:'MORE'}]
    }});
    assert.equal(receipt.isError,undefined);
    assert.equal(receipt.structuredContent.reconciliation_pass,true);
    assert.equal(receipt.structuredContent.rows[0].matches[0].is_immutable_pregame,true);
    assert.equal(receipt.structuredContent.can_execute,false);
    assert.equal(backend.calls.length,2);
    assert.equal(backend.calls[1].url,'/v17/prediction-receipts/lookup');

    // Hidden operations that share the acquired scope stay unreachable.
    for(const hidden of ['scoreWowProp','runWowV17DailySnapshot']){
      const response=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json',
        'mcp-session-id':ownerTransport.sessionId,Authorization:'Bearer '+fx.token()},
        body:JSON.stringify({jsonrpc:'2.0',method:'tools/call',id:9,params:{name:hidden,arguments:{}}})});
      assert.equal(response.status,403,hidden);
      const body=await response.json();
      assert.equal(body.error,'MCP_OAUTH_PERMISSION_DENIED');
      assert.equal(body.can_execute,false);
    }
    // A mixed JSON-RPC batch must be denied before any allowed call is dispatched.
    const mixedBatch=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json',
      'mcp-session-id':ownerTransport.sessionId,Authorization:'Bearer '+fx.token()},
      body:JSON.stringify([
        {jsonrpc:'2.0',method:'tools/call',id:10,params:{name:'getWowV17BackendHealth',arguments:{}}},
        {jsonrpc:'2.0',method:'tools/call',id:11,params:{name:'scoreWowProp',arguments:{}}}
      ])});
    assert.equal(mixedBatch.status,403);
    const mixedBody=await mixedBatch.json();
    assert.equal(mixedBody.error,'MCP_OAUTH_PERMISSION_DENIED');
    assert.equal(mixedBody.can_execute,false);
    assert.equal(backend.calls.length,2);

    // Restricted health-only grant keeps access to health and cannot score.
    const restrictedSessionId=randomUUID();
    const restrictedToken=fx.token({session_id:restrictedSessionId,app_metadata:{wow_permissions:['wow.runtime.read']}});
    const restrictedTransport=new StreamableHTTPClientTransport(endpoint,{requestInit:{headers:{Authorization:'Bearer '+restrictedToken}}});
    await restrictedClient.connect(restrictedTransport);
    assert.deepEqual((await restrictedClient.listTools()).tools.map(t=>t.name),['getWowV17BackendHealth']);
    const restrictedHealth=await restrictedClient.callTool({name:'getWowV17BackendHealth',arguments:{}});
    assert.equal(restrictedHealth.structuredContent.can_execute,false);
    assert.equal(backend.calls.length,3);
    assert.equal(backend.calls[2].url,'/health');
    const deniedScore=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json',
      'mcp-session-id':restrictedTransport.sessionId,Authorization:'Bearer '+restrictedToken},
      body:JSON.stringify({jsonrpc:'2.0',method:'tools/call',id:3,params:{name:'scoreWowPickRequest',arguments:VALID_ROW}})});
    assert.equal(deniedScore.status,403);
    const deniedBody=await deniedScore.json();
    assert.equal(deniedBody.error,'MCP_OAUTH_PERMISSION_DENIED');
    assert.equal(deniedBody.can_execute,false);
    assert.equal(backend.calls.length,3);

    // A restricted session cannot be upgraded by presenting a full owner token.
    const upgradeAttempt=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json',
      'mcp-session-id':restrictedTransport.sessionId,Authorization:'Bearer '+fx.token({session_id:restrictedSessionId})},
      body:JSON.stringify({jsonrpc:'2.0',method:'tools/call',id:4,params:{name:'scoreWowPickRequest',arguments:VALID_ROW}})});
    assert.equal(upgradeAttempt.status,403);
    assert.equal((await upgradeAttempt.json()).error,'MCP_OAUTH_SESSION_IDENTITY_MISMATCH');
    assert.equal(backend.calls.length,3);

    // Unauthorized identities, audiences and grant shapes fail closed.
    for(const [jwt,expected] of [
      ['',401],
      ['invalid',401],
      [fx.token({sub:randomUUID()}),403],
      [fx.token({client_id:randomUUID()}),401],
      [fx.token({aud:'authenticated'}),401],
      [fx.token({app_metadata:{wow_permissions:['wow.runtime.read','wow.predictions.score']}}),403],
      [fx.token({app_metadata:{wow_permissions:['wow.runtime.read','wow.predictions.score','wow.predictions.read','wow.daily.run']}}),403],
      [fx.token({session_id:randomUUID(),app_metadata:{wow_permissions:['wow.runtime.read']},scope:'openid wow.predictions.score'}),403]
    ]){
      const response=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json',
        ...(jwt?{Authorization:'Bearer '+jwt}:{})},
        body:JSON.stringify({jsonrpc:'2.0',method:'tools/list',id:1,params:{}})});
      assert.equal(response.status,expected);
      assert.equal((await response.json()).can_execute,false);
    }
    assert.equal(backend.calls.length,3);
  }finally{
    await ownerClient.close();
    await restrictedClient.close();
    child.kill();
    await new Promise(resolve=>backend.server.close(resolve));
  }
});
