(function(root,factory){if(typeof module==='object'&&module.exports)module.exports=factory();else root.WowScanClient=factory();})(typeof self!=='undefined'?self:this,function(){
'use strict';
const ORIGIN='https://wow-v17-mcp-candidate-0979556.onrender.com', KEY='wow_v17_active_scan_v1';
const safeId=v=>typeof v==='string'&&/^[A-Za-z0-9_-]{1,128}$/.test(v);
const pm=new Set(['NFL','NBA','WNBA','MLB']);
function guard(x){if(!x||x.can_execute!==false||x.governance?.can_execute!==false||x.governance?.terminal_authority!=='V17_TERMINAL_REDUCER')throw Error('GOVERNANCE_MISSING');const q=[x];while(q.length){const a=q.pop();if(a&&typeof a==='object'){if(a.can_execute===true)throw Error('GOVERNANCE_VIOLATION');q.push(...Object.values(a));}}return x;}
function date(now){const parts=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/Chicago',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date(now)).map(v=>[v.type,v.value]));return parts.year+'-'+parts.month+'-'+parts.day;}
async function run({store,token,fetchImpl=fetch,clock=Date.now,uuid=()=>crypto.randomUUID(),pause=ms=>new Promise(r=>setTimeout(r,ms)),progress=()=>{}}){
 if(!token)throw Error('OWNER_OAUTH_SESSION_REQUIRED');
 async function request(path,method='GET',body){const res=await fetchImpl(ORIGIN+path,{method,redirect:'error',cache:'no-store',credentials:'omit',signal:AbortSignal.timeout(30000),headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{})});if(!res.ok)throw Error('WOW_SCAN_HTTP_'+res.status);return guard(await res.json());}
 await request('/v1/extension/capabilities');
 const day=date(clock());let state=(await store.get(KEY))[KEY];
 if(!state||state.day!==day||(Number.isFinite(state.completed_at)&&clock()-state.completed_at>900000)){state={day,key:uuid()};await store.set({[KEY]:state});}
 if(!safeId(state.key))throw Error('INVALID_RESUME_STATE');
 if(!state.id){const s=await request('/v1/extension/scans','POST',{idempotency_key:state.key,requested_slate_date:day,requested_timezone:'America/Chicago'});if(!safeId(s.scan_id))throw Error('INVALID_SCAN_ID');state.id=s.scan_id;await store.set({[KEY]:state});}
 if(!safeId(state.id))throw Error('INVALID_SCAN_ID');
 for(let n=0;n<60;n++){
  const r=await request('/v1/extension/scans/'+state.id);if(r.scan_id!==state.id)throw Error('SCAN_ID_MISMATCH');
  progress(r.run_status);
  if(r.run_status==='COMPLETED'){if(!Array.isArray(r.candidates)||!Array.isArray(r.slips)||!Array.isArray(r.held))throw Error('INVALID_TERMINAL_SCAN');state.completed_at=state.completed_at||clock();await store.set({[KEY]:state});return r;}
  if(r.run_status==='FAILED')throw Error(r.last_error_code||'NATIVE_SCAN_FAILED');
  if(!['QUEUED','RUNNING'].includes(r.run_status))throw Error('UNKNOWN_SCAN_STATUS');
  await pause(5000);
 }
 throw Error('SCAN_STILL_RUNNING_CLICK_TO_RESUME');
}
return {run,guard,pm,ORIGIN,KEY};
});
