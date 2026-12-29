// Source-only transport adapter. No scoring, model promotion, or wager execution.
import {assertNoExecutionAuthority} from './v17_backend.js';
import {BACKEND_DEFAULT, TERMINAL_AUTHORITY} from './v17_contract.js';
const pm = new Set(['NFL','NBA','WNBA','MLB']);
const validId = v => typeof v==='string' && /^[A-Za-z0-9_-]{1,128}$/.test(v);
const proofId = v => typeof v==='string' && /^[A-Za-z0-9_.:@-]{1,256}$/.test(v);
const probability = v => typeof v==='number' && v>0 && v<1;
const governance = {can_execute:false,terminal_authority:TERMINAL_AUTHORITY};
const fresh = (v,now) => Number.isFinite(Date.parse(v)) && Date.parse(v)>now;
export function extractScoredRows(result, now=Date.now()){
  assertNoExecutionAuthority(result);
  if (!result || result.can_execute!==false || !Array.isArray(result.rows) || result.reconciliation?.balanced!==true || result.reconciliation.rows_in!==result.rows.length) throw Error('INVALID_DAILY_RESULT');
  const held=[], candidates=[], published=[];
  for (const row of result.rows) {
    if(row.lane==='MONEYLINE'){
      const native=extractNativePromotion(row,now);
      if(native.candidate)published.push(native.candidate);
      else held.push({sport:row.identity?.sport,reason:native.reason||'TEAM_EVENT_RECEIPT_ADAPTER_REQUIRED'});
      continue;
    }
    if(row.lane!=='PROPS'){held.push({sport:row.identity?.sport,reason:'TEAM_EVENT_RECEIPT_ADAPTER_REQUIRED'});continue;}
    const i=row.identity||{};
    for(const d of row.directions||[]){
      const reason = row.row_status!=='COMPLETED' || row.probability_publishable!==true ||
        d.stage_status!=='COMPLETED'||d.probability_publishable!==true||d.probability_rank_eligible!==true
        ? 'NATIVE_TERMINAL_HOLD' :
        !validId(d.prediction_id)||!probability(d.calibrated_probability)||!probability(d.calibrated_probability_lower_bound)||
        d.calibrated_probability_lower_bound>d.calibrated_probability||!i.event_id||!i.player||!i.sport||!i.stat_type||
        typeof i.line!=='number'||!Number.isFinite(i.line)||!['MORE','LESS'].includes(d.direction)||!fresh(i.event_start_time,now)
        ? 'SCORE_IDENTITY_OR_FRESHNESS_UNRESOLVED' : null;
      if(reason){held.push({sport:i.sport,reason});continue;}
      candidates.push({candidate_id:d.prediction_id,receipt_id:d.prediction_id,sport:i.sport,player:i.player,event_id:i.event_id,event_start_time:i.event_start_time,market:i.stat_type,line:i.line,direction:d.direction,probability:d.calibrated_probability,calibrated_lower_bound:d.calibrated_probability_lower_bound,market_card_eligible:row.market_card_eligible===true,market_offer_verified:row.market_offer_verification?.exact_offer_verified===true,propsmadness_required:pm.has(i.sport),can_execute:false});
    }
    if(!row.directions?.length)held.push({sport:i.sport,reason:'NO_DIRECTION_RESULT'});
  }
  const counts=new Map();for(const c of candidates)counts.set(c.candidate_id,(counts.get(c.candidate_id)||0)+1);
  const publishedCounts=new Map();for(const c of published)publishedCounts.set(c.candidate_id,(publishedCounts.get(c.candidate_id)||0)+1);
  const uniquePublished=published.filter(c=>{if(publishedCounts.get(c.candidate_id)===1)return true;held.push({sport:c.sport,reason:'DUPLICATE_NATIVE_PREDICTION_ID'});return false;});
  return {candidates:candidates.filter(c=>{if(counts.get(c.candidate_id)===1)return true;held.push({sport:c.sport,reason:'DUPLICATE_NATIVE_PREDICTION_ID'});return false;}),held,published:uniquePublished};
}
const PROMOTION_SCHEMA='wow.full-model-card-promotion.v1';
const NFL_MODEL='WOW_NFL_EVENT_FITTED_MODEL_V1';
const norm=v=>String(v??'').trim().toLowerCase().replace(/\s+/g,' ');
function extractNativePromotion(row,now){
  const i=row?.identity||{},p=row?.full_model_card_promotion;
  if(!p||typeof p!=='object'||p.promoted!==true)return {held:true};
  const fail=()=>({held:true,reason:'FULL_MODEL_CARD_PROMOTION_PROOF_INVALID'});
  const eventId=i.official_event_id||i.event_id;
  const eventStart=Date.parse(i.commence_time_utc||i.event_start_time||i.event_start_time_utc);
  if(row.row_status!=='COMPLETED'||row.probability_publishable!==true||row.market_card_eligible!==true||i.sport!=='NFL'||p.sport!=='NFL')return fail();
  if(p.schema_version!==PROMOTION_SCHEMA||p.status!=='FULL_MODEL_CARD_PROMOTED'||p.full_model_certified!==true||p.independent_probability_used!==false||p.can_execute!==false||p.terminal_authority!=='V17_TERMINAL_REDUCER')return fail();
  if(!Array.isArray(p.blockers)||p.blockers.length||!proofId(p.event_id)||!proofId(eventId)||!proofId(p.identity_event_id)||p.identity_event_id!==eventId)return fail();
  if(!Number.isFinite(eventStart)||eventStart<=now)return fail();
  const sr=p.scoring_receipt;
  if(!sr||typeof sr!=='object'||sr.model_provider_identity!==NFL_MODEL||!proofId(sr.event_prediction_id)||!proofId(sr.score_snapshot_id)||typeof sr.model_version!=='string'||!sr.model_version)return fail();
  if(!probability(p.calibrated_probability)||!probability(p.calibrated_lower_bound)||p.calibrated_lower_bound>p.calibrated_probability)return fail();
  if(typeof p.selected_participant!=='string'||!p.selected_participant||!['HOME','AWAY'].includes(p.selected_side))return fail();
  const home=norm(i.home_team),away=norm(i.away_team);if(!home||!away||home===away)return fail();
  if((p.selected_side==='HOME'&&norm(p.selected_participant)!==home)||(p.selected_side==='AWAY'&&norm(p.selected_participant)!==away))return fail();
  if(!proofId(p.feature_consumption_receipt_id)||p.feature_consumption_verification_status!=='VERIFIED')return fail();
  const mc=p.market_comparison;
  if(!mc||typeof mc!=='object'||mc.status!=='COMPARED'||mc.model_calibrated_probability!==p.calibrated_probability||mc.model_calibrated_lower_bound!==p.calibrated_lower_bound||mc.selected_side!==p.selected_side)return fail();
  if(!probability(mc.market_no_vig_probability)||!(mc.calibrated_lower_bound_edge>0)||Math.abs((p.calibrated_lower_bound-mc.market_no_vig_probability)-mc.calibrated_lower_bound_edge)>1e-6||mc.model_preferred_vs_market!==true||mc.market_probability_used_for_model!==false||mc.can_execute!==false||!proofId(mc.market_snapshot_id))return fail();
  const marketAt=Date.parse(mc.market_timestamp);
  if(!Number.isFinite(marketAt)||marketAt>now||marketAt>=eventStart)return fail();
  return {candidate:{candidate_id:sr.event_prediction_id,receipt_id:sr.event_prediction_id,sport:'NFL',event_id:p.event_id,event_start_time:i.commence_time_utc||i.event_start_time||i.event_start_time_utc,market:'MONEYLINE',line:null,selection:p.selected_participant,direction:p.selected_side,probability:p.calibrated_probability,calibrated_lower_bound:p.calibrated_lower_bound,market_no_vig_probability:mc.market_no_vig_probability,market_snapshot_id:mc.market_snapshot_id,market_timestamp:mc.market_timestamp,market_card_eligible:true,market_offer_verified:false,propsmadness_required:pm.has('NFL'),publication_status:'PUBLISHED',proof:p,can_execute:false}};
}
export function receiptMatches(c,r,now=Date.now()){
  const x=r?.matches?.[0],p=x?.prediction;
  return r?.status==='MATCHED'&&r.match_count===1&&x.is_immutable_pregame===true&&x.probability_publishable===true&&
   x.governed_prediction_id===c.receipt_id&&p?.prediction_id===c.receipt_id&&p.event_id===c.event_id&&p.sport===c.sport&&
   p.player===c.player&&p.stat_type===c.market&&p.line===c.line&&p.direction===c.direction&&
   x.calibrated_probability===c.probability&&x.calibrated_lower_bound===c.calibrated_lower_bound&&
   fresh(p.event_start_time,now)&&Date.parse(p.event_start_time)===Date.parse(c.event_start_time)&&
   Number.isFinite(Date.parse(p.model_timestamp))&&Date.parse(p.model_timestamp)<=now;
}
export async function transport(path,{method='GET',body,fetchImpl=fetch,env=process.env}={}){
  // Construct the destination from trusted configuration only. Never resolve a
  // caller-controlled string as a URL; permit only the four native routes.
  const url=new URL(env.WOW_V17_BACKEND_URL||BACKEND_DEFAULT);
  if(url.protocol!=='https:'||url.username||url.password||!env.WOW_ACTION_API_KEY)throw Error('BACKEND_AUTH_NOT_CONFIGURED');
  url.search='';url.hash='';
  if(method==='GET'&&path==='/health')url.pathname='/health';
  else if(method==='POST'&&path==='/v17/daily-snapshot-submit')url.pathname='/v17/daily-snapshot-submit';
  else if(method==='POST'&&path==='/v17/prediction-receipts/lookup')url.pathname='/v17/prediction-receipts/lookup';
  else {
    const poll=typeof path==='string'&&path.match(/^\/v17\/daily-snapshot-run\/([A-Za-z0-9_-]{1,128})$/);
    if(method!=='GET'||!poll)throw Error('NATIVE_ROUTE_NOT_ALLOWED');
    url.pathname='/v17/daily-snapshot-run/'+poll[1];
  }
  const response=await fetchImpl(url,{method,redirect:'error',headers:{Authorization:'Bearer '+env.WOW_ACTION_API_KEY,Accept:'application/json','Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{}),signal:AbortSignal.timeout(30000)});
  if(!response.ok)throw Error('BACKEND_HTTP_'+response.status);
  const data=await response.json();assertNoExecutionAuthority(data);if(data.can_execute!==false)throw Error('BACKEND_GOVERNANCE_MISSING');return data;
}
// The caller MUST authenticate an exact, explicitly admitted owner grant first.
// Daily submit persists native scan bookkeeping; it is not a wager operation.
export async function scanOperation(method,path,body,{native=transport,now=Date.now()}={}){
  if(method==='GET'&&path==='/v1/extension/capabilities'){
    const health=await native('/health');return {schema:'wow.extension.capabilities.v1',governance,health,scope:'NATIVE_DAILY_BOUNDED',can_execute:false};
  }
  if(method==='POST'&&path==='/v1/extension/scans'){
    if(!validId(body?.idempotency_key)||!/^\d{4}-\d\d-\d\d$/.test(body?.requested_slate_date)||body.requested_timezone!=='America/Chicago')throw Error('INVALID_SCAN_REQUEST');
    const r=await native('/v17/daily-snapshot-submit',{method:'POST',body:{requested_slate_date:body.requested_slate_date,requested_timezone:body.requested_timezone,lanes:['PROPS','MONEYLINE'],max_props:12,max_team_events:12,response_mode:'COMPACT',idempotency_key:body.idempotency_key}});
    if(!validId(r.run_id))throw Error('MISSING_NATIVE_SCAN_ID');
    return {schema:'wow.extension.scan.v1',scan_id:r.run_id,run_status:r.run_status,governance,can_execute:false};
  }
  const m=path.match(/^\/v1\/extension\/scans\/([A-Za-z0-9_-]{1,128})$/);
  if(method==='GET'&&m){
    const r=await native('/v17/daily-snapshot-run/'+m[1]);
    if(r.run_id!==m[1])throw Error('SCAN_ID_MISMATCH');
    const base={schema:'wow.extension.scan.v1',scan_id:r.run_id,run_status:r.run_status,governance,can_execute:false};
    if(r.run_status!=='COMPLETED')return {...base,last_error_code:r.last_error_code||null};
    if(!validId(r.result_run_id)||r.result?.run_id!==r.result_run_id)throw Error('NATIVE_RESULT_RUN_ID_MISMATCH');
    const nativeStatus=r.result?.run_status;
    if(!['COMPLETED','COMPLETED_WITH_ACQUISITION_BLOCKERS'].includes(nativeStatus))throw Error('NATIVE_DAILY_RUN_NOT_COMPLETED');
    const {candidates,held,published=[]}=extractScoredRows(r.result,now);
    const lookup=candidates.length?await native('/v17/prediction-receipts/lookup',{method:'POST',body:{rows:candidates.map(c=>({row_key:c.candidate_id,prediction_id:c.receipt_id,event_id:c.event_id,sport:c.sport,player:c.player,stat_type:c.market,line:c.line,direction:c.direction}))}}):{rows:[],reconciliation_pass:true};
    if(lookup.reconciliation_pass!==true||!Array.isArray(lookup.rows)||lookup.rows.length!==candidates.length)throw Error('RECEIPT_LOOKUP_RECONCILIATION_FAILED');
    const verified=[];
    for(const c of candidates){
      const matches=lookup.rows.filter(x=>x.row_key===c.candidate_id);
      if(matches.length!==1||!receiptMatches(c,matches[0],now)){held.push({sport:c.sport,reason:'IMMUTABLE_RECEIPT_MISMATCH'});continue;}
      // Native receipt proves the calibrated value, but does not currently expose
      // specialist/version, feature consumption or market-card authority. Do not upgrade.
      held.push({sport:c.sport,reason:'MODEL_ID_FEATURE_AND_CARD_PUBLICATION_RECEIPT_REQUIRED'});
      verified.push({candidate_id:c.candidate_id,sport:c.sport,receipt_id:c.receipt_id,receipt_verified:true,publication_status:'HOLD'});
    }
    // Published NFL rows skip the prop receipt lookup; their native promotion proof is the authority.
    for(const c of published)verified.push({candidate_id:c.candidate_id,sport:c.sport,receipt_id:c.receipt_id,receipt_verified:false,promotion_verified:true,publication_status:'PUBLISHED',market_card_eligible:true});
    return {...base,native_run_status:nativeStatus,native_blockers:r.result.blockers||[],coverage:r.result?.lane_reconciliation||null,verified_receipts:verified,candidates:published,slips:[],held};
  }
  throw Error('EXTENSION_ROUTE_NOT_FOUND');
}
