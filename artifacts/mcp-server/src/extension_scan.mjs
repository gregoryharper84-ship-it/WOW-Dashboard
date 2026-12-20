// Source-only transport adapter. No scoring, model promotion, or wager execution.
import {assertNoExecutionAuthority} from './v17_backend.js';
import {aggregateScope,defaultScopeState} from './extension_scope.mjs';
import {BACKEND_DEFAULT, TERMINAL_AUTHORITY} from './v17_contract.js';
const pm = new Set(['NFL','NBA','WNBA','MLB']);
const validId = v => typeof v==='string' && /^[A-Za-z0-9_-]{1,128}$/.test(v);
const probability = v => typeof v==='number' && v>0 && v<1;
const governance = {can_execute:false,terminal_authority:TERMINAL_AUTHORITY};
const fresh = (v,now) => Number.isFinite(Date.parse(v)) && Date.parse(v)>now;
export function extractScoredRows(result, now=Date.now()){
  assertNoExecutionAuthority(result);
  if (!result || result.can_execute!==false || !Array.isArray(result.rows) || result.reconciliation?.balanced!==true || result.reconciliation.rows_in!==result.rows.length) throw Error('INVALID_DAILY_RESULT');
  const held=[], candidates=[];
  for (const row of result.rows) {
    if(row.lane!=='PROPS'){held.push({sport:row.identity?.sport,reason:'TEAM_EVENT_RECEIPT_ADAPTER_REQUIRED'});continue;}
    const i=row.identity||{};
    // Canonical DailySnapshot rows store each scored direction under
    // row.result.outcomes[].payload. Keep the older directions[] shape as a
    // compatibility fallback, but never treat row.result as a direction.
    const outcomes=Array.isArray(row.result?.outcomes)?row.result.outcomes:
      (Array.isArray(row.directions)?row.directions:[]);
    for(const outcome of outcomes){
      const payload=outcome?.payload&&typeof outcome.payload==='object'?outcome.payload:outcome;
      const model=payload?.model_evidence&&typeof payload.model_evidence==='object'?payload.model_evidence:payload;
      const qualification=payload?.probability_qualification&&typeof payload.probability_qualification==='object'?payload.probability_qualification:{};
      const traversal=payload?.backend_traversal&&typeof payload.backend_traversal==='object'?payload.backend_traversal:{};
      const evidence=payload?.evidence&&typeof payload.evidence==='object'?payload.evidence:{};
      const prediction=payload?.prediction&&typeof payload.prediction==='object'?payload.prediction:{};
      const direction=outcome?.direction||payload?.direction;
      const predictionId=prediction.prediction_id||outcome?.prediction_id;
      const probabilityValue=model.calibrated_probability??payload.calibrated_probability;
      const lowerBound=model.calibrated_probability_lower_bound??payload.calibrated_probability_lower_bound??payload.calibrated_lower_bound;
      const rankEligible=qualification.rank_eligible===true||payload.rank_eligible===true||payload.probability_rank_eligible===true;
      const certifiedPath=payload.can_execute===false&&
        payload.probability_publishable===true&&payload.pick_rejected===false&&
        qualification.model_evaluated===true&&qualification.rank_eligible===true&&qualification.pick_rejected===false&&
        traversal.supabase_evidence==='PASS'&&traversal.governed_model==='PASS'&&
        traversal.controlling_specialist==='PASS'&&traversal.exact_route_artifact==='PASS'&&
        traversal.prediction_ledger_write==='PASS'&&
        evidence.ok===true&&evidence.hydration_status==='PASS';
      const reason = row.row_status!=='COMPLETED' || row.probability_publishable!==true ||
        (outcome?.status||outcome?.stage_status)!=='COMPLETED'||!rankEligible||!certifiedPath
        ? 'NATIVE_TERMINAL_OR_CERTIFICATION_HOLD' :
        !validId(predictionId)||!probability(probabilityValue)||!probability(lowerBound)||
        lowerBound>probabilityValue||!i.event_id||!i.player||!i.sport||!i.stat_type||
        typeof i.line!=='number'||!Number.isFinite(i.line)||!['MORE','LESS'].includes(direction)||!fresh(i.event_start_time,now)
        ? 'SCORE_IDENTITY_OR_FRESHNESS_UNRESOLVED' : null;
      if(reason){held.push({sport:i.sport,reason});continue;}
      candidates.push({candidate_id:predictionId,receipt_id:predictionId,sport:i.sport,player:i.player,event_id:i.event_id,event_start_time:i.event_start_time,market:i.stat_type,line:i.line,direction,probability:probabilityValue,calibrated_lower_bound:lowerBound,market_card_eligible:row.market_card_eligible===true,market_offer_verified:row.market_offer_verification?.exact_offer_verified===true,propsmadness_required:pm.has(i.sport),can_execute:false});
    }
    if(!outcomes.length)held.push({sport:i.sport,reason:'NO_DIRECTION_RESULT'});
  }
  const counts=new Map();for(const c of candidates)counts.set(c.candidate_id,(counts.get(c.candidate_id)||0)+1);
  return {candidates:candidates.filter(c=>{if(counts.get(c.candidate_id)===1)return true;held.push({sport:c.sport,reason:'DUPLICATE_NATIVE_PREDICTION_ID'});return false;}),held};
}
export function receiptMatches(c,r,now=Date.now()){
  const x=r?.matches?.[0],p=x?.prediction;
  const hash=v=>typeof v==='string'&&/^[a-f0-9]{64}$/i.test(v);
  const modelIdentity= p?.model_provider_identity==='WOW_PROP_FITTED_MODEL_V1' &&
    typeof p.model_family==='string'&&p.model_family.length>0 &&
    typeof p.model_artifact_version==='string'&&p.model_artifact_version.length>0 &&
    hash(p.model_artifact_checksum)&&hash(p.model_bundle_fingerprint) &&
    ['PROSPECTIVE_CERTIFIED','CERTIFIED'].includes(p.model_artifact_lifecycle_state) &&
    typeof p.feature_schema_version==='string'&&p.feature_schema_version.length>0 &&
    typeof p.feature_transform_version==='string'&&p.feature_transform_version.length>0 &&
    hash(p.feature_snapshot_hash)&&hash(p.training_dataset_hash)&&
    typeof p.training_code_sha==='string'&&/^[a-f0-9]{40}$/i.test(p.training_code_sha) &&
    typeof p.specialist_version==='string'&&p.specialist_version.length>0 &&
    p.controlling_specialist===p.specialist_version &&
    typeof p.certification_id==='string'&&p.certification_id.length>0;
  return r?.status==='MATCHED'&&r.match_count===1&&x.is_immutable_pregame===true&&x.probability_publishable===true&&
   x.governed_prediction_id===c.receipt_id&&p?.prediction_id===c.receipt_id&&p.event_id===c.event_id&&p.sport===c.sport&&
   p.player===c.player&&p.stat_type===c.market&&p.line===c.line&&p.direction===c.direction&&
   x.calibrated_probability===c.probability&&x.calibrated_lower_bound===c.calibrated_lower_bound&&modelIdentity&&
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
  else if(method==='POST'&&path==='/v17/daily-snapshot-slip-proposals')url.pathname='/v17/daily-snapshot-slip-proposals';
  else {
    const poll=typeof path==='string'&&path.match(/^\/v17\/daily-snapshot-run\/([A-Za-z0-9_-]{1,128})$/);
    const detail=typeof path==='string'&&path.match(/^\/v17\/daily-snapshot-run\/([A-Za-z0-9_-]{1,128})\/rows\?offset=(0|[1-9]\d*)&limit=([1-9]\d*)$/);
    if(method!=='GET'||(!poll&&!detail))throw Error('NATIVE_ROUTE_NOT_ALLOWED');
    if(poll)url.pathname='/v17/daily-snapshot-run/'+poll[1];
    else{
      const offset=Number(detail[2]),limit=Number(detail[3]);
      if(!Number.isSafeInteger(offset)||offset>10000||!Number.isSafeInteger(limit)||limit>25)throw Error('NATIVE_ROUTE_NOT_ALLOWED');
      url.pathname='/v17/daily-snapshot-run/'+detail[1]+'/rows';
      url.searchParams.set('offset',String(offset));url.searchParams.set('limit',String(limit));
    }
  }
  const response=await fetchImpl(url,{method,redirect:'error',headers:{Authorization:'Bearer '+env.WOW_ACTION_API_KEY,Accept:'application/json','Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{}),signal:AbortSignal.timeout(30000)});
  if(!response.ok)throw Error('BACKEND_HTTP_'+response.status);
  const data=await response.json();assertNoExecutionAuthority(data);if(data.can_execute!==false)throw Error('BACKEND_GOVERNANCE_MISSING');return data;
}
async function readDailyRows(r,native){
    let dailyResult=r.result;
    if(dailyResult.response_mode==='COMPACT'){
      const retrieval=dailyResult.row_detail_retrieval;
      if(retrieval?.mode!=='PAGED'||(retrieval.detail_available!==true&&retrieval.rows_available!==0)||!Number.isSafeInteger(retrieval.rows_available)||retrieval.rows_available<0)throw Error('NATIVE_DAILY_ROW_DETAIL_UNAVAILABLE');
      const detailedRows=[];let offset=0,pages=0;
      while(detailedRows.length<retrieval.rows_available){
        if(++pages>20)throw Error('NATIVE_DAILY_ROW_DETAIL_PAGE_LIMIT');
        const page=await native('/v17/daily-snapshot-run/'+r.result_run_id+'/rows?offset='+offset+'&limit=25');
        if(page.run_id!==r.result_run_id||page.status!=='OK'||!Array.isArray(page.rows)||page.rows.length===0)throw Error('NATIVE_DAILY_ROW_DETAIL_RETRIEVAL_FAILED');
        for(const item of page.rows){
          if(item.run_id!==r.result_run_id||item.row_index!==detailedRows.length||!item.detail||typeof item.detail!=='object'||item.detail.lane!==item.lane||item.detail.row_status!==item.row_status)throw Error('NATIVE_DAILY_ROW_DETAIL_IDENTITY_MISMATCH');
          detailedRows.push(item.detail);
        }
        if(page.next_offset===null||page.next_offset===undefined)break;
        if(!Number.isSafeInteger(page.next_offset)||page.next_offset<=offset)throw Error('NATIVE_DAILY_ROW_DETAIL_PAGINATION_INVALID');
        offset=page.next_offset;
      }
      if(detailedRows.length!==retrieval.rows_available)throw Error('NATIVE_DAILY_ROW_DETAIL_COUNT_MISMATCH');
      dailyResult={...dailyResult,rows:detailedRows};
    }
    return dailyResult;
}
async function publishRows(dailyResult,native,now){
    const {candidates,held}=extractScoredRows(dailyResult,now);
    const lookup={rows:[]};
    for(let offset=0;offset<candidates.length;offset+=50){
      const batch=candidates.slice(offset,offset+50);
      const page=await native('/v17/prediction-receipts/lookup',{method:'POST',body:{rows:batch.map(c=>({row_key:c.candidate_id,prediction_id:c.receipt_id,event_id:c.event_id,sport:c.sport,player:c.player,stat_type:c.market,line:c.line,direction:c.direction}))}});
      if(page.reconciliation_pass!==true||!Array.isArray(page.rows)||page.rows.length!==batch.length)throw Error('RECEIPT_LOOKUP_RECONCILIATION_FAILED');
      lookup.rows.push(...page.rows);
    }
    const verified=[];
    const publishedCandidates=[];
    for(const c of candidates){
      const matches=lookup.rows.filter(x=>x.row_key===c.candidate_id);
      if(matches.length!==1||!receiptMatches(c,matches[0],now)){held.push({sport:c.sport,reason:'IMMUTABLE_RECEIPT_MISMATCH'});continue;}
      const p=matches[0].matches[0].prediction;
      const candidate={
        candidate_id:c.candidate_id,score_receipt_id:c.receipt_id,receipt_id:c.receipt_id,
        prediction_id:c.receipt_id,player:c.player,league:c.sport,market:c.market,
        stat_type:c.market,exact_line:String(c.line),raw_line:String(c.line),direction:c.direction,
        event_id:c.event_id,event_start_time:c.event_start_time,
        model_id:p.specialist_version,specialist_version:p.specialist_version,
        model_provider_identity:p.model_provider_identity,model_family:p.model_family,
        model_artifact_version:p.model_artifact_version,model_artifact_checksum:p.model_artifact_checksum,
        model_bundle_fingerprint:p.model_bundle_fingerprint,model_artifact_lifecycle_state:p.model_artifact_lifecycle_state,
        feature_schema_version:p.feature_schema_version,feature_transform_version:p.feature_transform_version,
        feature_snapshot_hash:p.feature_snapshot_hash,training_dataset_hash:p.training_dataset_hash,
        training_code_sha:p.training_code_sha,certification_id:p.certification_id,
        controlling_specialist:p.controlling_specialist,calibration_status:p.calibration_status,
        probability:c.probability,calibrated_lower_bound:c.calibrated_lower_bound,
        rank_eligible:true,display_authorized:true,receipt_verified:true,
        market_offer_verified:false,market_card_eligible:false,
        propsmadness_required:pm.has(c.sport),can_execute:false
      };
      verified.push({candidate_id:c.candidate_id,sport:c.sport,receipt_id:c.receipt_id,receipt_verified:true,publication_status:'WOW_MODEL_CANDIDATE'});
      publishedCandidates.push(candidate);
    }
    return {verified_receipts:verified,candidates:publishedCandidates,held};
}
// The caller MUST authenticate an exact, explicitly admitted owner grant first.
// Daily submit persists native scan bookkeeping; it is not a wager operation.
export async function scanOperation(method,path,body,{native=transport,now=Date.now(),scopeState=defaultScopeState}={}){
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
    if(r.result?.prop_scope_receipt)throw Error('SCOPE_CHILD_NOT_ROOT');
    // New native root coverage drives separate canonical sport/page scans.
    if(r.result?.lane_reconciliation?.PROPS?.canonical_sport_coverage){
      const scoped=await aggregateScope(r,{native,readDaily:readDailyRows,publish:publishRows,now,scopeState});
      if(scoped.run_status!=='COMPLETED')return {...base,native_run_status:nativeStatus,native_blockers:r.result.blockers||[],coverage:r.result.lane_reconciliation,...scoped,slips:[]};
      const runIds=[...new Set(Object.values(scoped.scope_coverage?.by_sport||{}).flatMap(s=>Array.isArray(s.pages)?s.pages.map(p=>p.result_run_id||p.run_id):[]).filter(validId))];
      // Canonical pagination is not current external acquisition proof. Keep the
      // model proposals closed until the independent scope admission gate says yes.
      if(scoped.scope_coverage?.canonical_eligible_rows_reconciled!==true||
         scoped.scope_coverage?.optimizer_allowed!==true||!runIds.length){
        return {...base,native_run_status:nativeStatus,native_blockers:r.result.blockers||[],coverage:r.result.lane_reconciliation,...scoped,
          slips:[],proposal_status:'HELD_CURRENT_ACQUISITION_AND_FULL_BOARD_CONFIDENCE_REQUIRED',
          proposal_held:(scoped.scope_coverage.admission_blockers||['CURRENT_ACQUISITION_AND_FULL_BOARD_CONFIDENCE_REQUIRED']).map(reason=>({reason,can_execute:false}))};
      }
      const proposal=await native('/v17/daily-snapshot-slip-proposals',{method:'POST',body:{run_ids:runIds}});
      if(proposal.can_execute!==false||!Array.isArray(proposal.slips))throw Error('SLIP_PROPOSAL_RESPONSE_INVALID');
      const candidateIds=new Set((scoped.candidates||[]).map(c=>c.candidate_id));
      for(const slip of proposal.slips){
        if(!Array.isArray(slip.candidate_ids)||slip.candidate_ids.length<2||
           slip.candidate_ids.some(id=>!candidateIds.has(id)))throw Error('SLIP_CANDIDATE_NOT_IN_VERIFIED_SCAN');
      }
      return {...base,native_run_status:nativeStatus,native_blockers:r.result.blockers||[],coverage:r.result.lane_reconciliation,...scoped,
        slips:proposal.slips,proposal_status:proposal.status,proposal_held:proposal.held||[]};
    }
    // Compatibility with an old deployed backend; never imply full-board coverage.
    const dailyResult=await readDailyRows(r,native);
    const published=await publishRows(dailyResult,native,now);
    return {...base,native_run_status:nativeStatus,native_blockers:r.result.blockers||[],coverage:r.result?.lane_reconciliation||null,scope_coverage:{scope:'LEGACY_BOUNDED_ONLY',full_board_claim_allowed:false,optimizer_allowed:false,promising_count_claim_allowed:false,optimizer_admission:'HELD_NATIVE_SCOPE_RECEIPT_REQUIRED',can_execute:false},...published,slips:[],proposal_status:'HELD_NATIVE_SCOPE_RECEIPT_REQUIRED',proposal_held:[{reason:'NATIVE_SCOPE_RECEIPT_REQUIRED',can_execute:false}]};
  }
  throw Error('EXTENSION_ROUTE_NOT_FOUND');
}
