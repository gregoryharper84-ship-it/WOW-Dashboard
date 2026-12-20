// Separate public PKCE client. ChatGPT's Stage 2/3 resource and allowlist stay unchanged.
import {verifyOAuthAccessToken,V17OAuthError} from './v17_oauth.js';
const ROOT='https://wow-v17-mcp-candidate-0979556.onrender.com';
const ISSUER='https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1';
export const EXTENSION_RESOURCE=ROOT+'/v1/extension';
export const EXTENSION_GRANTS=Object.freeze(['wow.runtime.read','wow.daily.run','wow.predictions.read']);
const uuid=/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
export function extensionConfig(owner,env=process.env){
 if(env.WOW_MCP_EXTENSION_SCAN_ENABLED!=='1')return null;
 const client=env.WOW_MCP_EXTENSION_CLIENT_ID, extensionId=env.WOW_MCP_EXTENSION_ID;
 if(!owner||env.WOW_MCP_HEALTH_ONLY!=='1'||env.WOW_MCP_AUTH_MODE!=='oauth'||!uuid.test(client)||client===owner.client||!/^[a-p]{32}$/.test(extensionId)||owner.issuer!==ISSUER||!uuid.test(owner.owner))throw Error('EXTENSION_CONFIG_INVALID');
 return Object.freeze({owner:owner.owner,client,extensionId,callback:'https://'+extensionId+'.chromiumapp.org/wow',issuer:ISSUER,key:owner.key,resource:EXTENSION_RESOURCE,extension:true});
}
export function metadata(config){
 return {can_execute:false,client_id:config.client,redirect_uri:config.callback,authorization_endpoint:ISSUER+'/oauth/authorize',resource:EXTENSION_RESOURCE,scope:'openid',challenge_method:'S256'};
}
export function assertExtensionOwner(ctx,config){
 const p=ctx?.payload||{},grants=p.app_metadata?.wow_permissions;
 const ok=ctx?.mode==='oauth'&&ctx.subject===config.owner&&ctx.clientId===config.client&&p.aud===EXTENSION_RESOURCE&&uuid.test(ctx.sessionId)&&p.role==='authenticated'&&p.is_anonymous===false&&Array.isArray(grants)&&grants.length===EXTENSION_GRANTS.length&&new Set(grants).size===grants.length&&EXTENSION_GRANTS.every(x=>grants.includes(x))&&ctx.permissions instanceof Set&&[...ctx.permissions].every(x=>x==='openid'||EXTENSION_GRANTS.includes(x));
 if(!ok)throw new V17OAuthError('EXTENSION_OWNER_DENIED','Dedicated owner extension session required',{status:403});
 return ctx;
}
export async function verifyExtension(token,config,verify=verifyOAuthAccessToken){
 const ctx=await verify(token,{issuer:ISSUER,audience:EXTENSION_RESOURCE,jwksUrl:ISSUER+'/.well-known/jwks.json',allowedClientIds:new Set([config.client]),clockSkewSeconds:0});
 return assertExtensionOwner(ctx,config);
}
export async function exchangeCode(body,config,{fetchImpl=fetch,verify=verifyOAuthAccessToken}={}){
 if(!body||Object.keys(body).sort().join(',')!=='code,code_verifier'||typeof body.code!=='string'||!/^[A-Za-z0-9._~-]{10,2048}$/.test(body.code)||typeof body.code_verifier!=='string'||!/^[A-Za-z0-9._~-]{43,128}$/.test(body.code_verifier))throw new V17OAuthError('EXTENSION_PKCE_REQUEST_INVALID','Invalid public OAuth code exchange',{status:400});
 const response=await fetchImpl(ISSUER+'/oauth/token',{method:'POST',redirect:'error',cache:'no-store',signal:AbortSignal.timeout(15000),headers:{'Content-Type':'application/x-www-form-urlencoded',Accept:'application/json'},body:new URLSearchParams({grant_type:'authorization_code',client_id:config.client,redirect_uri:config.callback,code:body.code,code_verifier:body.code_verifier})});
 if(!response.ok)throw new V17OAuthError('EXTENSION_CODE_EXCHANGE_FAILED','OAuth code exchange failed',{status:401});
 const payload=await response.json();
 if(typeof payload.access_token!=='string')throw new V17OAuthError('EXTENSION_TOKEN_MISSING','OAuth access token missing',{status:401});
 const ctx=await verifyExtension(payload.access_token,config,verify);
 // No refresh token or provider credentials returned; session expires naturally.
 return {access_token:payload.access_token,expires_at:ctx.expiresAt,can_execute:false};
}
