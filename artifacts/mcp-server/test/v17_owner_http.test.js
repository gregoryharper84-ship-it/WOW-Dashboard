import {test} from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID,generateKeyPairSync,sign} from 'node:crypto';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createServer} from 'node:net';
import {fileURLToPath} from 'node:url';
import {Client} from '@modelcontextprotocol/sdk/client/index.js';
import {StreamableHTTPClientTransport} from '@modelcontextprotocol/sdk/client/streamableHttp.js';

test('OAuth HTTP rejects other identities before tool dispatch and lists health only', {timeout:15000},async()=>{
  const portProbe=createServer();
  portProbe.listen(0,'127.0.0.1');
  await once(portProbe,'listening');
  const port=portProbe.address().port;
  await new Promise(r=>portProbe.close(r));
  const {publicKey,privateKey}=generateKeyPairSync('ec',{namedCurve:'P-256'});
  const jwk={...publicKey.export({format:'jwk'}),kid:'local',alg:'ES256'};
  const issuer='https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1';
  const aud='https://wow-v17-mcp-candidate-0979556.onrender.com/mcp';
  const client_id=randomUUID(),sub=randomUUID(),session_id=randomUUID();
  const claims={sub,client_id,session_id,iss:issuer,aud,is_anonymous:false,role:'authenticated',
    exp:Math.floor(Date.now()/1000)+120,app_metadata:{wow_permissions:['wow.runtime.read']}};
  function token(patch={}){
    const msg=[{kid:'local',alg:'ES256'},{...claims,...patch}].map(x=>Buffer.from(JSON.stringify(x)).toString('base64url')).join('.');
    return msg+'.'+sign('sha256',Buffer.from(msg),{key:privateKey,dsaEncoding:'ieee-p1363'}).toString('base64url');
  }
  // No remote keys or backend calls. Only this child process sees the fixture.
  const preload=`globalThis.fetch=async url=>{
    if(String(url)!=='${issuer}/.well-known/jwks.json')throw Error('Unexpected outbound call');
    return Response.json({keys:[${JSON.stringify(jwk)}]});
  }`;
  const child=spawn(process.execPath,['--import','data:text/javascript,'+encodeURIComponent(preload),
    fileURLToPath(new URL('../src/v17_http.js',import.meta.url))],{env:{
      PORT:String(port),WOW_MCP_AUTH_MODE:'oauth',WOW_MCP_HEALTH_ONLY:'1',
      WOW_MCP_OAUTH_OWNER_SUBJECT:sub,WOW_MCP_OAUTH_OWNER_CLIENT_ID:client_id,
      WOW_MCP_OAUTH_ALLOWED_CLIENT_IDS:client_id,WOW_MCP_OAUTH_ISSUER:issuer,
      WOW_MCP_OAUTH_RESOURCE_URL:aud,WOW_MCP_OAUTH_SCOPES_SUPPORTED:'openid',
      WOW_MCP_SUPABASE_PUBLISHABLE_KEY:'sb_publishable_fixture',
      WOW_MCP_OAUTH_CALLBACK:'https://chatgpt.com/connector/oauth/test'
    }});
  const endpoint=new URL('http://127.0.0.1:'+port+'/mcp');
  const client=new Client({name:'owner-test',version:'1'});
  try{
    await Promise.race([once(child.stdout,'data'),once(child,'exit').then(()=>{throw Error('Startup failed')})]);
    const transport=new StreamableHTTPClientTransport(endpoint,{requestInit:{headers:{Authorization:'Bearer '+token()}}});
    await client.connect(transport);
    assert.deepEqual((await client.listTools()).tools.map(t=>t.name),['getWowV17BackendHealth']);
    for(const [jwt,expected,name='getWowV17BackendHealth'] of [['',401],['invalid',401],[token({sub:randomUUID()}),403],
      [token({client_id:randomUUID()}),401],[token({session_id:randomUUID()}),403],
      [token({exp:1}),401],[token({aud:'authenticated'}),401],[token(),403,'scoreWowProp']]){
      const response=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json',
        'mcp-session-id':transport.sessionId,...(jwt?{Authorization:'Bearer '+jwt}:{})},
        body:JSON.stringify({jsonrpc:'2.0',method:'tools/call',id:2,params:{name,arguments:{}}})});
      assert.equal(response.status,expected);
      assert.equal((await response.json()).can_execute,false);
    }
  }finally{await client.close();child.kill();}
});
