import {test} from 'node:test';
import assert from 'node:assert/strict';
import {extractScoredRows,receiptMatches,scanOperation,transport} from '../src/extension_scan.mjs';
const now=Date.parse('2026-12-20T14:00:00Z'),event='2026-12-20T20:00:00Z';
const row={lane:'PROPS',row_status:'COMPLETED',probability_publishable:true,identity:{sport:'NBA',event_id:'event1',event_start_time:event,player:'Synthetic',stat_type:'POINTS',line:5.5},directions:[{direction:'MORE',stage_status:'COMPLETED',probability_rank_eligible:true,probability_publishable:true,prediction_id:'pred1',calibrated_probability:.71,calibrated_probability_lower_bound:.62}]};
const result={run_id:'result1',run_status:'COMPLETED',can_execute:false,rows:[row],reconciliation:{balanced:true,rows_in:1}};
const receipt={row_key:'pred1',status:'MATCHED',match_count:1,matches:[{is_immutable_pregame:true,probability_publishable:true,governed_prediction_id:'pred1',calibrated_probability:.71,calibrated_lower_bound:.62,prediction:{prediction_id:'pred1',event_id:'event1',sport:'NBA',player:'Synthetic',stat_type:'POINTS',line:5.5,direction:'MORE',event_start_time:event,model_timestamp:'2026-12-20T13:55:00Z',model_provider_identity:'WOW_PROP_FITTED_MODEL_V1',model_family:'NBA_PROP_ROLLING_FITTED_V1',model_artifact_version:'NBA_POINTS_ROLLING_FITTED_V1_2026_09_20',model_artifact_checksum:'b'.repeat(64),model_bundle_fingerprint:'c'.repeat(64),model_artifact_lifecycle_state:'PROSPECTIVE_CERTIFIED',feature_schema_version:'PROP_FEATURES_V1',feature_transform_version:'NBA_PROP_ROLLING_FORM_V1',feature_snapshot_hash:'d'.repeat(64),training_dataset_hash:'e'.repeat(64),training_code_sha:'f'.repeat(40),specialist_version:'wow.nba-player-prop-probability-expert@1',certification_id:'NBA-POINTS-OFFLINE-2026-09-20',controlling_specialist:'wow.nba-player-prop-probability-expert@1'}}]};
test('native terminal is never upgraded',()=>{assert.equal(extractScoredRows({...result,rows:[{...row,row_status:'HELD'}]},now).candidates.length,0)});
test('receipt exact probability and thesis binding',()=>{const c=extractScoredRows(result,now).candidates[0];assert.equal(receiptMatches(c,receipt,now),true);assert.equal(receiptMatches({...c,line:6.5},receipt,now),false);assert.equal(receiptMatches({...c,probability:.72},receipt,now),false);assert.equal(receiptMatches(c,receipt,Date.parse(event)),false)});
test('execution flag rejected deeply',()=>assert.throws(()=>extractScoredRows({...result,rows:[{...row,can_execute:true}]},now)));
test('native submit, poll, immutable lookup emits a model candidate but no slip before PropsMadness verification',async()=>{const calls=[];const native=async(path,opts)=>{calls.push([path,opts]);if(path.endsWith('submit'))return {run_id:'scan-1',run_status:'QUEUED'};if(path.endsWith('scan-1'))return {run_id:'scan-1',run_status:'COMPLETED',result_run_id:'result1',result};return {reconciliation_pass:true,rows:[receipt]}};const s=await scanOperation('POST','/v1/extension/scans',{idempotency_key:'req-1',requested_slate_date:'2026-12-20',requested_timezone:'America/Chicago'},{native,now});assert.equal(s.scan_id,'scan-1');const r=await scanOperation('GET','/v1/extension/scans/scan-1',null,{native,now});assert.equal(r.verified_receipts.length,1);assert.equal(r.candidates.length,1);assert.equal(r.candidates[0].model_id,'wow.nba-player-prop-probability-expert@1');assert.equal(r.candidates[0].market_offer_verified,false);assert.equal(r.candidates[0].display_authorized,true);assert.equal(r.slips.length,0);assert.equal(calls[2][1].body.rows[0].prediction_id,'pred1')});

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

test('model identity or feature provenance missing keeps the row held',()=>{const c=extractScoredRows(result,now).candidates[0];const bad={...receipt,matches:[{...receipt.matches[0],prediction:{...receipt.matches[0].prediction,feature_snapshot_hash:null}}]};assert.equal(receiptMatches(c,bad,now),false);});
