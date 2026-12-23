(function(root,factory){if(typeof module==='object'&&module.exports)module.exports=factory();else root.WowOwnerSession=factory();})(typeof self!=='undefined'?self:this,function(){
'use strict';
const ORIGIN='https://wow-v17-mcp-candidate-0979556.onrender.com', AUTHORIZE='https://iczfhsmjrrafhvcpmqhr.supabase.co/auth/v1/oauth/authorize';
const KEY='wow_owner_session_v2';
const b64=bytes=>btoa(String.fromCharCode(...bytes)).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
async function getToken({identity,store,fetchImpl=fetch,cryptoImpl=crypto,clock=Date.now}){
 const callback=identity.getRedirectURL('wow'),old=(await store.get(KEY))[KEY];
 if(old?.callback===callback&&typeof old.token==='string'&&Number.isFinite(old.expires_at)&&old.expires_at*1000>clock()+30000)return old.token;
 await store.remove(KEY);
 const call=async(method,body)=>{
  const r=await fetchImpl(ORIGIN+'/v1/extension/session',{method,redirect:'error',credentials:'omit',cache:'no-store',signal:AbortSignal.timeout(30000),headers:{'Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{})});
  if(!r.ok)throw Error('OWNER_SESSION_HTTP_'+r.status);
  const x=await r.json();if(x.can_execute!==false)throw Error('OWNER_SESSION_GOVERNANCE_INVALID');return x;
 };
 const config=await call('GET');
 if(config.redirect_uri!==callback||config.authorization_endpoint!==AUTHORIZE||config.resource!==ORIGIN+'/v1/extension'||config.scope!=='openid'||config.challenge_method!=='S256'||!(/^[0-9a-f-]{36}$/).test(config.client_id))throw Error('EXTENSION_REGISTRATION_MISMATCH');
 const state=b64(cryptoImpl.getRandomValues(new Uint8Array(32))),verifier=b64(cryptoImpl.getRandomValues(new Uint8Array(32)));
 const challenge=b64(new Uint8Array(await cryptoImpl.subtle.digest('SHA-256',new TextEncoder().encode(verifier))));
 const url=new URL(AUTHORIZE);
 url.search=new URLSearchParams({response_type:'code',client_id:config.client_id,redirect_uri:callback,scope:'openid',state,code_challenge:challenge,code_challenge_method:'S256'}).toString();
 const result=await identity.launchWebAuthFlow({url:url.href,interactive:true});
 if(!result)throw Error('OWNER_CONSENT_CANCELLED');
 const returned=new URL(result);
 if(returned.origin+returned.pathname!==callback||returned.username||returned.password||returned.hash||returned.searchParams.getAll('state').length!==1||returned.searchParams.get('state')!==state||returned.searchParams.has('error')||returned.searchParams.getAll('code').length!==1||!returned.searchParams.get('code'))throw Error('OWNER_OAUTH_CALLBACK_INVALID');
 const x=await call('POST',{code:returned.searchParams.get('code'),code_verifier:verifier});
 if(typeof x.access_token!=='string'||!Number.isFinite(x.expires_at)||x.expires_at*1000<=clock()+30000)throw Error('OWNER_SESSION_TOKEN_INVALID');
 await store.set({[KEY]:{token:x.access_token,expires_at:x.expires_at,callback}});
 return x.access_token;
}
return {getToken,KEY};
});
