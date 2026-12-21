// Canonical-only, bounded research transport. Never authorizes full-board/optimizer claims.
import {createHash} from 'node:crypto';

const SPORTS=['BOXING','CRICKET','MLB','MMA','NBA','NCAAB','NCAAF','NFL','NHL','PGA','SOCCER','TENNIS','WNBA'];
const PAGE=12, MAX_PAGES=32, MAX_STATES=8, TTL=6*60*60*1000;
const count=v=>Number.isSafeInteger(v)&&v>=0;
const id=v=>typeof v==='string'&&/^[A-Za-z0-9_-]{1,128}$/.test(v);
const snapshotId=v=>typeof v==="string"&&v.length>0&&v.length<=512;
const hash=v=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
export const defaultScopeState=new Map();

function init(root){
 const r=root.result, cov=r?.lane_reconciliation?.PROPS?.canonical_sport_coverage, sports=cov?.by_sport;
 if(r?.can_execute!==false||r.reconciliation?.balanced!==true||!Array.isArray(r.rows)||r.reconciliation.rows_in!==r.rows.length||
   !sports||typeof sports!=='object'||Array.isArray(sports)||cov.balanced!==true||
   !count(cov.eligible_rows)||Object.keys(sports).some(s=>!SPORTS.includes(s)||!count(sports[s]?.eligible_rows))||
   Object.values(sports).reduce((a,s)=>a+s.eligible_rows,0)!==cov.eligible_rows||
   !/^\d{4}-\d{2}-\d{2}$/.test(r.requested_slate_date)||r.requested_timezone!=='America/Chicago')throw Error('SCOPE_ROOT_COVERAGE_INVALID');
 const acquisition=r.prop_acquisition||r.lane_reconciliation?.PROPS?.acquisition||{};
 const attempted=Number.isInteger(acquisition.attempted)?acquisition.attempted:0;
 const persisted=Number.isInteger(acquisition.persisted)?acquisition.persisted:0;
 const currentAcquisitionComplete=acquisition.status==='COMPLETED'&&attempted>0&&persisted>0;
 const pmSupportedSports=['NFL','NBA','WNBA','MLB'];
 const configuredAcquisitionSports=['NFL','NBA','MLB'];
 const missingPmAcquisitionSports=pmSupportedSports.filter(s=>!configuredAcquisitionSports.includes(s));
 const externalBoard=r.external_board_coverage_receipt||r.lane_reconciliation?.PROPS?.external_board_coverage_receipt||{};
 const externalBoardVerified=externalBoard.status==='VERIFIED'&&externalBoard.complete===true&&externalBoard.fresh===true&&externalBoard.source==='PropsMadness';
 const bySport=Object.fromEntries(SPORTS.map(s=>{
   const n=sports[s]?.eligible_rows||0;
   return [s,{eligible_rows:n,scored_rows:0,status:n?'PENDING':'NOT_DISCOVERED_IN_CANONICAL_MANIFEST',offset:0,manifest_hash:null,pages:[],ids:new Set(),replacementAttempts:0,replacementGeneration:0}];
 }));
 return {resultId:root.result_run_id,date:r.requested_slate_date,tz:r.requested_timezone,bySport,
   currentAcquisition:{status:acquisition.status||'NOT_AVAILABLE',attempted,persisted,complete:currentAcquisitionComplete,configured_sports:configuredAcquisitionSports,required_pm_sports:pmSupportedSports,missing_pm_sports:missingPmAcquisitionSports},
   externalBoardVerified,
   pageCount:0,pageAttempts:0,seenRunIds:new Set(),seenResultIds:new Set(),candidates:[],verified:[],held:[],touched:Date.now(),busy:null};
}

function coverage(state){
 const by_sport=Object.fromEntries(Object.entries(state.bySport).map(([sport,s])=>[sport,{
  eligible_rows:s.eligible_rows,scored_rows:s.scored_rows,status:s.status,manifest_hash:s.manifest_hash,pages:s.pages,child_replacements:s.replacementAttempts||0
 }]));
 const canonicalReconciled=Object.values(by_sport).every(s=>s.status==='CANONICAL_SCOPE_RECONCILED'||s.status==='NOT_DISCOVERED_IN_CANONICAL_MANIFEST');
 const admissionBlockers=[];
 if(!canonicalReconciled)admissionBlockers.push('CANONICAL_SPORT_SCOPE_NOT_RECONCILED');
 if(state.currentAcquisition?.complete!==true)admissionBlockers.push('CURRENT_PROP_ACQUISITION_RECEIPT_MISSING_OR_INCOMPLETE');
 for(const sport of state.currentAcquisition?.missing_pm_sports||[])admissionBlockers.push('PROPSMADNESS_SOURCE_ACQUISITION_UNAVAILABLE:'+sport);
 if(state.externalBoardVerified!==true)admissionBlockers.push('EXTERNAL_BOARD_COVERAGE_RECEIPT_REQUIRED');
 const optimizerAllowed=admissionBlockers.length===0;
 return {scope:'CANONICAL_ELIGIBLE_PROP_MANIFEST',by_sport,pages_reconciled:state.pageCount,pages_submitted:state.pageAttempts,
  canonical_eligible_rows_reconciled:canonicalReconciled,current_acquisition:state.currentAcquisition,
  external_board_coverage_verified:state.externalBoardVerified,admission_blockers:admissionBlockers,
  full_board_claim_allowed:optimizerAllowed,optimizer_allowed:optimizerAllowed,promising_count_claim_allowed:optimizerAllowed,
  optimizer_admission:optimizerAllowed?'PASS':'HELD_CURRENT_ACQUISITION_AND_FULL_BOARD_CONFIDENCE_REQUIRED',can_execute:false};
}
function pending(s){return s.status==='PENDING';}
function fail(state,sport,status){
 const s=state.bySport[sport];s.status=status;
 state.held.push({sport,reason:status,can_execute:false});
}
function result(state,root,now){
 const done=!Object.values(state.bySport).some(pending);
 const scope_coverage=coverage(state);
 if(!done)return {run_status:'RUNNING',scope_coverage,candidates:[],verified_receipts:[],slips:[],held:[]};
 // An incomplete sport's candidates cannot be passed off as a reconciled set.
 const counts=new Map();
 for(const c of state.candidates)counts.set(c.candidate_id,(counts.get(c.candidate_id)||0)+1);
 const held=[...state.held], candidates=state.candidates.filter(c=>{
   const sport=c.league;
   let reason=null;
   if(state.bySport[sport]?.status!=='CANONICAL_SCOPE_RECONCILED')reason='INCOMPLETE_CANONICAL_SPORT';
   else if(counts.get(c.candidate_id)!==1)reason='DUPLICATE_NATIVE_PREDICTION_ID';
   else if(!Number.isFinite(Date.parse(c.event_start_time))||Date.parse(c.event_start_time)<=now)reason='SCORE_IDENTITY_OR_FRESHNESS_UNRESOLVED';
   if(reason){held.push({sport,reason,can_execute:false});return false;}return true;
 });
 const allowed=new Set(candidates.map(c=>c.candidate_id));
 for(const row of root.result.rows||[])if(row.lane==='MONEYLINE')held.push({sport:row.identity?.sport,reason:'TEAM_EVENT_RECEIPT_ADAPTER_REQUIRED'});
 return {run_status:'COMPLETED',scope_coverage,candidates,verified_receipts:state.verified.filter(c=>allowed.has(c.candidate_id)),slips:[],held};
}

async function step(state,root,{native,readDaily,publish,now}){
 const sport=SPORTS.find(s=>pending(state.bySport[s]));
 if(!sport)return result(state,root,now);
 const s=state.bySport[sport], offset=s.offset;
 if(!s.child&&state.pageAttempts>=MAX_PAGES){
   for(const key of SPORTS.filter(key=>pending(state.bySport[key])))fail(state,key,'SCOPE_PAGE_BUDGET_EXCEEDED');
   return result(state,root,now);
 }
 // Stable native idempotency keys make the bounded in-memory cache optional:
 // a restarted gateway resumes by replaying the same native run identities.
 if(!s.child){
  const prop_scope={sport,offset,...(s.manifest_hash?{manifest_hash:s.manifest_hash}:{})};
  const idempotency_key=createHash('sha256').update(JSON.stringify([root.run_id,state.resultId,sport,offset,s.manifest_hash,s.replacementGeneration||0])).digest('hex');
  const sub=await native('/v17/daily-snapshot-submit',{method:'POST',body:{requested_slate_date:state.date,
   requested_timezone:state.tz,lanes:['PROPS'],max_props:PAGE,max_team_events:0,response_mode:'COMPACT',idempotency_key,prop_scope}});
  if(!id(sub.run_id)||sub.run_id===root.run_id||state.seenRunIds.has(sub.run_id))throw Error('SCOPE_CHILD_ID_INVALID');
  s.child=sub.run_id;state.pageAttempts++;
 }
 const child=await native('/v17/daily-snapshot-run/'+s.child);
 if(child.run_id!==s.child)throw Error('SCOPE_CHILD_ID_INVALID');
 if(['QUEUED','RUNNING'].includes(child.run_status))return result(state,root,now);
 if(child.run_status==='FAILED'&&child.last_error_code==='ASYNC_DAILY_WORKER_EXCEPTION:ValidationError'&&s.replacementAttempts<1){
   // A pre-contract worker may have claimed a scoped payload before the
   // compatibility migration was applied. Never mutate/requeue its immutable
   // terminal row: submit one fresh child identity after the submit preflight
   // confirms that legacy workers are now excluded from scoped work.
   s.replacementAttempts++;s.replacementGeneration++;state.seenRunIds.add(s.child);s.child=null;
   return step(state,root,{native,readDaily,publish,now});
 }
 if(child.run_status!=='COMPLETED'){
   fail(state,sport,'SCOPE_CHILD_FAILED');return result(state,root,now);
 }
 const r=child.result, p=r?.prop_scope_receipt;
 const status=p?.status;
 if(status!=='PAGE_RECONCILED'){
  fail(state,sport,['SCOPE_MANIFEST_DRIFT','SCOPE_MANIFEST_READ_INCOMPLETE','SCOPE_MANIFEST_IDENTITY_INVALID',
     'NO_CANONICAL_SCOPE_ROWS','SCOPE_OFFSET_OUT_OF_RANGE','SCOPE_PAGE_RECONCILIATION_FAILED'].includes(status)?status:'SCOPE_PAGE_INVALID');
  return result(state,root,now);
 }
 const expected=Math.min(PAGE,s.eligible_rows-offset), next=offset+expected<s.eligible_rows?offset+expected:null;
 const ids=p.selected_snapshot_ids;
 const valid=id(child.result_run_id)&&child.result_run_id!==state.resultId&&!state.seenResultIds.has(child.result_run_id)&&r.run_id===child.result_run_id&&r.run_status==='COMPLETED'&&r.can_execute===false&&
  p.can_execute===false&&p.page_reconciled===true&&p.full_board_claim_allowed===false&&
  r.requested_slate_date===state.date&&r.requested_timezone===state.tz&&p.requested_slate_date===state.date&&p.requested_timezone===state.tz&&
  p.sport===sport&&p.offset===offset&&p.limit===PAGE&&p.scope_eligible_rows===s.eligible_rows&&
  hash(p.manifest_hash)&&(!s.manifest_hash||s.manifest_hash===p.manifest_hash)&&
  p.selected_rows===expected&&p.next_offset===next&&Array.isArray(ids)&&ids.length===expected&&
  ids.every(x=>snapshotId(x)&&!s.ids.has(x))&&new Set(ids).size===ids.length&&
  r.row_detail_persistence?.detail_available===true&&r.row_detail_persistence?.rows_persisted===expected&&
  r.reconciliation?.balanced===true&&r.reconciliation.rows_in===expected;
 if(!valid){fail(state,sport,'SCOPE_PAGE_INVALID');return result(state,root,now);}
 let detail;
 try{detail=await readDaily(child,native);}
 catch(error){
  if(typeof error?.message==='string'&&error.message.startsWith('NATIVE_DAILY_ROW_DETAIL_')){
   fail(state,sport,'SCOPE_PAGE_DETAIL_INVALID');return result(state,root,now);
  }
  throw error;
 }
 if(detail.rows.length!==expected||detail.rows.some((row,i)=>row.lane!=='PROPS'||row.identity?.sport!==sport||row.identity?.source_snapshot_id!==ids[i])){
  fail(state,sport,'SCOPE_PAGE_INVALID');return result(state,root,now);
 }
 let pub;
 try{pub=await publish(detail,native,now);}
 catch(error){
  if(['INVALID_DAILY_RESULT','RECEIPT_LOOKUP_RECONCILIATION_FAILED'].includes(error?.message)){
   fail(state,sport,'SCOPE_PAGE_RECEIPT_RECONCILIATION_FAILED');return result(state,root,now);
  }
  throw error;
 }
 // Commit the cursor only after the native result, detail, and immutable candidate lookup reconcile.
 s.manifest_hash=p.manifest_hash;ids.forEach(x=>s.ids.add(x));
 s.pages.push({run_id:child.run_id,result_run_id:child.result_run_id,offset,scored_rows:expected,manifest_hash:p.manifest_hash});
 s.scored_rows+=expected;s.offset=offset+expected;state.seenRunIds.add(child.run_id);state.seenResultIds.add(child.result_run_id);s.child=null;state.pageCount++;
 state.candidates.push(...pub.candidates);state.verified.push(...pub.verified_receipts);state.held.push(...pub.held);
 if(next===null)s.status='CANONICAL_SCOPE_RECONCILED';
 return result(state,root,now);
}

export async function aggregateScope(root,{scopeState=defaultScopeState,...options}){
 const key=root.run_id;
 for(const [k,s] of scopeState)if(!s.busy&&Date.now()-s.touched>TTL)scopeState.delete(k);
 let state=scopeState.get(key);
 if(!state){
  if(scopeState.size>=MAX_STATES){
   const evict=[...scopeState].filter(([,s])=>!s.busy).sort((a,b)=>a[1].touched-b[1].touched)[0];
   if(!evict)throw Error('SCOPE_RUN_CACHE_BUSY');
   scopeState.delete(evict[0]);
  }
  state=init(root);scopeState.set(key,state);
 }
 if(state.resultId!==root.result_run_id)throw Error('SCOPE_ROOT_IDENTITY_CHANGED');
 state.touched=Date.now();
 if(state.busy)return state.busy;
 state.busy=step(state,root,options);
 try{return await state.busy;}finally{state.busy=null;}
}
