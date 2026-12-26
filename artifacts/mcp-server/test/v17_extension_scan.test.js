import {test} from 'node:test';
import assert from 'node:assert/strict';
import {extractScoredRows,receiptMatches,scanOperation,transport} from '../src/extension_scan.mjs';
const now=Date.parse('2026-12-20T14:00:00Z'),event='2026-12-20T20:00:00Z';
const row={lane:'PROPS',row_status:'COMPLETED',probability_publishable:true,identity:{sport:'NBA',event_id:'event1',event_start_time:event,player:'Synthetic',stat_type:'POINTS',line:5.5},directions:[{direction:'MORE',stage_status:'COMPLETED',probability_rank_eligible:true,probability_publishable:true,prediction_id:'pred1',calibrated_probability:.71,calibrated_probability_lower_bound:.62}]};
const result={run_id:'result1',run_status:'COMPLETED',can_execute:false,rows:[row],reconciliation:{balanced:true,rows_in:1}};
const receipt={row_key:'pred1',status:'MATCHED',match_count:1,matches:[{is_immutable_pregame:true,probability_publishable:true,governed_prediction_id:'pred1',calibrated_probability:.71,calibrated_lower_bound:.62,prediction:{prediction_id:'pred1',event_id:'event1',sport:'NBA',player:'Synthetic',stat_type:'POINTS',line:5.5,direction:'MORE',event_start_time:event,model_timestamp:'2026-12-20T13:55:00Z'}}]};
test('native terminal is never upgraded',()=>{assert.equal(extractScoredRows({...result,rows:[{...row,row_status:'HELD'}]},now).candidates.length,0)});
test('receipt exact probability and thesis binding',()=>{const c=extractScoredRows(result,now).candidates[0];assert.equal(receiptMatches(c,receipt,now),true);assert.equal(receiptMatches({...c,line:6.5},receipt,now),false);assert.equal(receiptMatches({...c,probability:.72},receipt,now),false);assert.equal(receiptMatches(c,receipt,Date.parse(event)),false)});
test('execution flag rejected deeply',()=>assert.throws(()=>extractScoredRows({...result,rows:[{...row,can_execute:true}]},now)));
test('native submit, poll, immutable lookup and explicit publication hold',async()=>{const calls=[];const native=async(path,opts)=>{calls.push([path,opts]);if(path.endsWith('submit'))return {run_id:'scan-1',run_status:'QUEUED'};if(path.endsWith('scan-1'))return {run_id:'scan-1',run_status:'COMPLETED',result_run_id:'result1',result};return {reconciliation_pass:true,rows:[receipt]}};const s=await scanOperation('POST','/v1/extension/scans',{idempotency_key:'req-1',requested_slate_date:'2026-12-20',requested_timezone:'America/Chicago'},{native,now});assert.equal(s.scan_id,'scan-1');  const r=await scanOperation('GET','/v1/extension/scans/scan-1',null,{native,now});assert.equal(r.verified_receipts.length,1);assert.equal(r.verified_receipts[0].receipt_verified,true);assert.equal(r.verified_receipts[0].promotion_verified,undefined);assert.equal(r.candidates.length,0);assert.equal(r.slips.length,0);assert.equal(calls[2][1].body.rows[0].prediction_id,'pred1');assert.equal(r.held[0].reason,'MODEL_ID_FEATURE_AND_CARD_PUBLICATION_RECEIPT_REQUIRED')});

test('duplicate predictions stay held',()=>{const r=extractScoredRows({...result,rows:[row,row],reconciliation:{balanced:true,rows_in:2}},now);assert.equal(r.candidates.length,0);assert.equal(r.held.length,2)});
test('unbalanced Daily result rejected before publishing',()=>assert.throws(()=>extractScoredRows({...result,reconciliation:{balanced:false,rows_in:1}},now),/INVALID_DAILY_RESULT/));

test('transport rejects non-allowlisted routes before attaching backend credentials',async()=>{
  let calls=0;
  const fetchImpl=async()=>{calls++;return {ok:true,json:async()=>({can_execute:false})}};
  const env={WOW_V17_BACKEND_URL:'https://backend.example',WOW_ACTION_API_KEY:'synthetic'};
  for(const path of ['/admin','https://backend.example/admin','//backend.example/admin','/v17/daily-snapshot-run/../health','/v17/daily-snapshot-run/x?redirect=evil','/v17/daily-snapshot-run/x%2f..','//evil.example/health']){
    await assert.rejects(transport(path,{fetchImpl,env}),/NATIVE_ROUTE_NOT_ALLOWED/);
  }
  assert.equal(calls,0);
});
test('transport binds validated native poll id to configured HTTPS origin and forbids redirects',async()=>{
  const env={WOW_V17_BACKEND_URL:'https://backend.example',WOW_ACTION_API_KEY:'synthetic'};
  await transport('/v17/daily-snapshot-run/scan-1',{env,fetchImpl:async(url,opts)=>{
    assert.equal(url.href,'https://backend.example/v17/daily-snapshot-run/scan-1');
    assert.equal(opts.redirect,'error');assert.equal(opts.headers.Authorization,'Bearer synthetic');
    return {ok:true,json:async()=>({can_execute:false})};
  }});
});
test('transport rejects mismatched route methods and insecure backend configuration',async()=>{
  const unexpected=async()=>assert.fail('unexpected credential-bearing request');
  const env={WOW_V17_BACKEND_URL:'https://backend.example',WOW_ACTION_API_KEY:'synthetic'};
  await assert.rejects(transport('/health',{method:'POST',fetchImpl:unexpected,env}),/NATIVE_ROUTE_NOT_ALLOWED/);
  await assert.rejects(transport('/v17/daily-snapshot-submit',{fetchImpl:unexpected,env}),/NATIVE_ROUTE_NOT_ALLOWED/);
  for(const base of ['http://backend.example','https://user:pass@backend.example']){
    await assert.rejects(transport('/health',{fetchImpl:unexpected,env:{...env,WOW_V17_BACKEND_URL:base}}),/BACKEND_AUTH_NOT_CONFIGURED/);
  }
});
const promoNow=Date.parse('2026-12-20T14:00:00Z'),eventStart='2026-12-20T20:00:00Z';
const promotion={schema_version:'wow.full-model-card-promotion.v1',status:'FULL_MODEL_CARD_PROMOTED',promoted:true,full_model_certified:true,sport:'NFL',event_id:'2026_16_BUF_KC',identity_event_id:'evt-nfl-1',selected_participant:'BUF',selected_side:'HOME',scoring_receipt:{model_provider_identity:'WOW_NFL_EVENT_FITTED_MODEL_V1',model_version:'nfl-outright-win-v1',event_prediction_id:'pred-nfl-1',score_snapshot_id:'snap-nfl-1'},calibrated_probability:.68,calibrated_lower_bound:.62,feature_consumption_receipt_id:'fcr-1',feature_consumption_verification_status:'VERIFIED',market_comparison:{status:'COMPARED',selected_side:'HOME',model_calibrated_probability:.68,model_calibrated_lower_bound:.62,market_no_vig_probability:.56,calibrated_lower_bound_edge:.06,model_preferred_vs_market:true,market_probability_used_for_model:false,market_snapshot_id:'mkt-1',market_timestamp:'2026-12-20T13:45:00Z',can_execute:false},independent_probability_used:false,blockers:[],terminal_authority:'V17_TERMINAL_REDUCER',can_execute:false};
const moneylineRow={lane:'MONEYLINE',row_status:'COMPLETED',probability_publishable:true,market_card_eligible:true,identity:{sport:'NFL',official_event_id:'evt-nfl-1',commence_time_utc:eventStart,home_team:'BUF',away_team:'KC'},full_model_card_promotion:promotion};
const moneylineResult={run_id:'result1',run_status:'COMPLETED',can_execute:false,rows:[moneylineRow],reconciliation:{balanced:true,rows_in:1}};
test('promoted Daily NFL card row publishes without a prop receipt lookup',async()=>{
  const calls=[];
  const native=async(path,opts)=>{calls.push(path);if(path.endsWith('submit'))return {run_id:'scan-1',run_status:'QUEUED'};if(path.endsWith('scan-1'))return {run_id:'scan-1',run_status:'COMPLETED',result_run_id:'result1',result:moneylineResult};throw Error('unexpected '+path);};
  const s=await scanOperation('POST','/v1/extension/scans',{idempotency_key:'req-1',requested_slate_date:'2026-12-20',requested_timezone:'America/Chicago'},{native,now:promoNow});
  assert.equal(s.scan_id,'scan-1');
  const r=await scanOperation('GET','/v1/extension/scans/scan-1',null,{native,now:promoNow});
  assert.equal(r.candidates.length,1);
  assert.equal(r.candidates[0].candidate_id,'pred-nfl-1');
  assert.equal(r.candidates[0].selection,'BUF');
  assert.equal(r.candidates[0].direction,'HOME');
  assert.equal(r.candidates[0].publication_status,'PUBLISHED');
  assert.equal(r.candidates[0].market_no_vig_probability,.56);
  assert.equal(r.candidates[0].can_execute,false);
  assert.equal(r.slips.length,0);
  assert.equal(r.verified_receipts[0].publication_status,'PUBLISHED');
  assert.equal(r.verified_receipts[0].receipt_verified,false);
  assert.equal(r.verified_receipts[0].promotion_verified,true);
  assert.equal(calls.some(path=>path.includes('prediction-receipts')),false);
});
test('promoted NFL row with invalid proof or non-promoted status stays held',()=>{
  const tampered={...moneylineRow,full_model_card_promotion:{...promotion,market_comparison:{...promotion.market_comparison,calibrated_lower_bound_edge:-.01}}};
  const bad=extractScoredRows({...moneylineResult,rows:[tampered]},promoNow);
  assert.equal(bad.published.length,0);
  assert.equal(bad.held[0].reason,'FULL_MODEL_CARD_PROMOTION_PROOF_INVALID');
  const heldRow={...moneylineRow,full_model_card_promotion:{...promotion,promoted:false}};
  const held=extractScoredRows({...moneylineResult,rows:[heldRow]},promoNow);
  assert.equal(held.published.length,0);
  assert.equal(held.held[0].reason,'TEAM_EVENT_RECEIPT_ADAPTER_REQUIRED');
});
test('native proof keeps provider alias identity and allows colon snapshot ids',()=>{
  const colonRow={...moneylineRow,full_model_card_promotion:{...promotion,market_comparison:{...promotion.market_comparison,market_snapshot_id:'rundown_market_evidence:evt-nfl-1:2026-12-20T13:45:00Z'}}};
  const ok=extractScoredRows({...moneylineResult,rows:[colonRow]},promoNow);
  assert.equal(ok.published.length,1);
  assert.equal(ok.published[0].event_id,'2026_16_BUF_KC');
  assert.equal(ok.published[0].proof.identity_event_id,'evt-nfl-1');
});
test('promoted proof with missing team identity or duplicate prediction stays held',()=>{
  const noTeams={...moneylineRow,identity:{...moneylineRow.identity,home_team:undefined,away_team:undefined}};
  const missing=extractScoredRows({...moneylineResult,rows:[noTeams]},promoNow);
  assert.equal(missing.published.length,0);
  assert.equal(missing.held[0].reason,'FULL_MODEL_CARD_PROMOTION_PROOF_INVALID');
  const duplicate=extractScoredRows({...moneylineResult,rows:[moneylineRow,moneylineRow],reconciliation:{balanced:true,rows_in:2}},promoNow);
  assert.equal(duplicate.published.length,0);
  assert.equal(duplicate.held.length,2);
});
