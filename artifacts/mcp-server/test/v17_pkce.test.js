import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash,randomUUID } from 'node:crypto';
import { startAuthorization,exchangeAuthorization,refreshAuthorization } from '@modelcontextprotocol/sdk/client/auth.js';

// SDK contract fixture only. Supabase and ChatGPT still require live acceptance.
test('S256 code exchange, replay rejection and refresh rotation against isolated issuer fixture',async()=>{
  const issuer='https://fixture.invalid/auth/v1';
  const clientInformation={client_id:randomUUID()};
  const redirectUrl='https://chatgpt.com/connector/oauth/test';
  const resource=new URL('https://wow-v17-mcp-candidate-0979556.onrender.com/mcp');
  const metadata={authorization_endpoint:issuer+'/oauth/authorize',token_endpoint:issuer+'/oauth/token',
    response_types_supported:['code'],code_challenge_methods_supported:['S256'],token_endpoint_auth_methods_supported:['none']};
  const state=randomUUID();
  const options={metadata,clientInformation,resource,redirectUrl,scope:'openid',state};
  await assert.rejects(startAuthorization(issuer,{...options,metadata:{...metadata,code_challenge_methods_supported:['plain']}}));
  const {authorizationUrl,codeVerifier}=await startAuthorization(issuer,options);
  const params=authorizationUrl.searchParams;
  const digest=v=>createHash('sha256').update(v).digest('base64url');
  assert.equal(params.get('code_challenge_method'),'S256');
  assert.equal(params.get('code_challenge'),digest(codeVerifier));
  assert.equal(params.get('state'),state);
  let used=false,refresh;
  const authorizationCode=randomUUID();
  const fetchFn=async(url,{body})=>{
    assert.equal(String(url),metadata.token_endpoint);
    const p=new URLSearchParams(body);
    assert.equal(p.get('client_id'),clientInformation.client_id);
    assert.equal(p.get('resource'),resource.href);
    const ok=p.get('grant_type')==='authorization_code'
      ? !used && p.get('code')===authorizationCode && p.get('redirect_uri')===redirectUrl &&
        digest(p.get('code_verifier'))===params.get('code_challenge')
      : refresh && p.get('grant_type')==='refresh_token' && p.get('refresh_token')===refresh;
    if(!ok)return Response.json({error:'invalid_grant'},{status:400});
    used=true;
    refresh=randomUUID();
    return Response.json({access_token:randomUUID(),refresh_token:refresh,token_type:'Bearer',expires_in:300});
  };
  const exchange=v=>exchangeAuthorization(issuer,{...options,fetchFn,authorizationCode,codeVerifier:v,redirectUri:redirectUrl});
  await assert.rejects(exchange('wrong'),/InvalidGrantError/i);
  const first=await exchange(codeVerifier);
  await assert.rejects(exchange(codeVerifier),/InvalidGrantError/i);
  const renew=()=>refreshAuthorization(issuer,{...options,fetchFn,refreshToken:first.refresh_token});
  const second=await renew();
  assert.notEqual(first.refresh_token,second.refresh_token);
  await assert.rejects(renew(),/InvalidGrantError/i);
});
