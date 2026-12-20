import {test} from 'node:test';
import assert from 'node:assert/strict';
import {extractScoredRows,receiptMatches,scanOperation,transport} from '../src/extension_scan.mjs';
const now=Date.parse('2026-12-20T14:00:00Z'),event='2026-12-20T20:00:00Z';
const modelEvidence=(prob,lower)=>({provider_identity:'WOW_PROP_FITTED_MODEL_V1',model_family:'NBA_PROP_ROLLING_FITTED_V1',model_artifact_version:'NBA_POINTS_ROLLING_FITTED_V1_2026_09_20',model_artifact_checksum:'b'.repeat(64),bundle_fingerprint:'c'.repeat(64),model_lifecycle_state:'PROSPECTIVE_CERTIFIED',feature_schema_version:'PROP_FEATURES_V1',feature_transform_version:'NBA_PROP_ROLLING_FORM_V1',specialist_version:'wow.nba-player-prop-probability-expert@1',certification_id:'NBA-POINTS-OFFLINE-2026-09-20',calibrated_probability:prob,calibrated_probability_lower_bound:lower,calibration_status:'CALIBRATED'});
const makeOutcome=(direction,id,prob,lower)=>({direction,status:'COMPLETED',payload:{can_execute:false,probability_publishable:true,pick_rejected:false,model_evidence:modelEvidence(prob,lower),probability_qualification:{model_evaluated:true,rank_eligible:true,pick_rejected:false},backend_traversal:{supabase_evidence:'PASS',governed_model:'PASS',controlling_specialist:'PASS',exact_route_artifact:'PASS',prediction_ledger_write:'PASS'},evidence:{ok:true,hydration_status:'PASS'},prediction:{prediction_id:id}}});
const row={lane:'PROPS',row_status:'COMPLETED',probability_publishable:true,identity:{sport:'NBA',event_id:'event1',event_start_time:event,player:'Synthetic',stat_type:'POINTS',line:5.5},result:{outcomes:[makeOutcome('MORE','pred1',.71,.62),makeOutcome('LESS','pred2',.29,.22)],can_execute:false}};
const result={run_id:'result1',run_status:'COMPLETED',can_execute:false,rows:[row],reconciliation:{balanced:true,rows_in:1}};
const compactResult={...result,response_mode:'COMPACT',rows:[{lane:'PROPS',row_status:'COMPLETED',identity:row.identity}],row_detail_retrieval:{mode:'PAGED',detail_available:true,rows_available:1}};
const makeReceipt=(id,direction,prob,lower)=>({row_key:id,status:'MATCHED',match_count:1,matches:[{is_immutable_pregame:true,probability_publishable:true,governed_prediction_id:id,calibrated_probability:prob,calibrated_lower_bound:lower,prediction:{prediction_id:id,event_id:'event1',sport:'NBA',player:'Synthetic',stat_type:'POINTS',line:5.5,direction,event_start_time:event,model_timestamp:'2026-12-20T13:55:00Z',model_provider_identity:'WOW_PROP_FITTED_MODEL_V1',model_family:'NBA_PROP_ROLLING_FITTED_V1',model_artifact_version:'NBA_POINTS_ROLLING_FITTED_V1_2026_09_20',model_artifact_checksum:'b'.repeat(64),model_bundle_fingerprint:'c'.repeat(64),model_artifact_lifecycle_state:'PROSPECTIVE_CERTIFIED',feature_schema_version:'PROP_FEATURES_V1',feature_transform_version:'NBA_PROP_ROLLING_FORM_V1',feature_snapshot_hash:'d'.repeat(64),training_dataset_hash:'e'.repeat(64),training_code_sha:'f'.repeat(40),specialist_version:'wow.nba-player-prop-probability-expert@1',certification_id:'NBA-POINTS-OFFLINE-2026-09-20',controlling_specialist:'wow.nba-player-prop-probability-expert@1'}}]});
const receipts=[makeReceipt('pred1','MORE',.71,.62),makeReceipt('pred2','LESS',.29,.22)];
test('native terminal is never upgraded',()=>{assert.equal(extractScoredRows({...result,rows:[{...row,row_status:'HELD'}]},now).candidates.length,0)});
test('receipt exact probability and thesis binding',()=>{const c=extractScoredRows(result,now).candidates[0];assert.equal(receiptMatches(c,receipts[0],now),true);assert.equal(receiptMatches({...c,line:6.5},receipts[0],now),false);assert.equal(receiptMatches({...c,probability:.72},receipts[0],now),false);assert.equal(receiptMatches(c,receipts[0],Date.parse(event)),false)});
test('execution flag rejected deeply',()=>assert.throws(()=>extractScoredRows({...result,rows:[{...row,can_execute:true}]},now)));
test('native submit, poll, immutable lookup emits a model candidate but no slip before PropsMadness verification',async()=>{const calls=[];const native=async(path,opts)=>{calls.push([path,opts]);if(path.endsWith('submit'))return {run_id:'scan-1',run_status:'QUEUED'};if(path.endsWith('scan-1'))return {run_id:'scan-1',run_status:'COMPLETED',result_run_id:'result1',result:compactResult};if(path.includes('/rows?'))return {run_id:'result1',status:'OK',rows:[{run_id:'result1',row_index:0,lane:'PROPS',row_status:'COMPLETED',identity:row.identity,detail:row}],next_offset:null};return {reconciliation_pass:true,rows:receipts}};const s=await scanOperation('POST','/v1/extension/scans',{idempotency_key:'req-1',requested_slate_date:'2026-12-20',requested_timezone:'America/Chicago'},{native,now});assert.equal(s.scan_id,'scan-1');const r=await scanOperation('GET','/v1/extension/scans/scan-1',null,{native,now});assert.equal(r.verified_receipts.length,2);assert.equal(r.candidates.length,2);assert.equal(r.candidates[0].model_id,'wow.nba-player-prop-probability-expert@1');assert.equal(r.candidates[0].market_offer_verified,false);assert.equal(r.candidates[0].display_authorized,true);assert.equal(r.slips.length,0);assert.equal(calls[3][1].body.rows[0].prediction_id,'pred1')});

test('duplicate predictions stay held',()=>{const r=extractScoredRows({...result,rows:[row,row],reconciliation:{balanced:true,rows_in:2}},now);assert.equal(r.candidates.length,0);assert.equal(r.held.length,4)});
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

test('model identity or feature provenance missing keeps the row held',()=>{const c=extractScoredRows(result,now).candidates[0];const bad={...receipts[0],matches:[{...receipts[0].matches[0],prediction:{...receipts[0].matches[0].prediction,feature_snapshot_hash:null}}]};assert.equal(receiptMatches(c,bad,now),false);});

test('canonical DailySnapshot result.outcomes contract is consumed without directions[]',()=>{
 const extracted=extractScoredRows(result,now);
 assert.deepEqual(extracted.candidates.map(x=>x.candidate_id),['pred1','pred2']);
 assert.equal(extracted.candidates[0].probability,.71);
 assert.equal(extracted.candidates[0].calibrated_lower_bound,.62);
 assert.equal(extracted.candidates[0].direction,'MORE');
});
test('uncertified nested Daily outcome remains held even if outer row is completed',()=>{
 const badOutcome={...row.result.outcomes[1],payload:{...row.result.outcomes[1].payload,backend_traversal:{...row.result.outcomes[1].payload.backend_traversal,prediction_ledger_write:'NOT_ATTEMPTED'}}};
 const bad={...row,result:{outcomes:[row.result.outcomes[0],badOutcome]}};
 const extracted=extractScoredRows({...result,rows:[bad]},now);
 assert.equal(extracted.candidates.length,1);
 assert.ok(extracted.held.some(x=>x.reason==='NATIVE_TERMINAL_OR_CERTIFICATION_HOLD'));
});

test('transport allows only the authenticated bounded slip proposal route',async()=>{
 const env={WOW_V17_BACKEND_URL:'https://backend.example',WOW_ACTION_API_KEY:'synthetic'};
 await transport('/v17/daily-snapshot-run/slip-proposals',{method:'POST',body:{run_ids:['result-1']},env,fetchImpl:async(url,opts)=>{
  assert.equal(url.href,'https://backend.example/v17/daily-snapshot-run/slip-proposals');
  assert.equal(opts.method,'POST');assert.equal(opts.redirect,'error');
  assert.equal(opts.headers.Authorization,'Bearer synthetic');
  return {ok:true,json:async()=>({can_execute:false,slips:[]})};
 }});
 await assert.rejects(transport('/v17/daily-snapshot-run/slip-proposals',{env,fetchImpl:async()=>assert.fail('GET must not be allowed')}),/NATIVE_ROUTE_NOT_ALLOWED/);
});
test('transport allows only bounded authenticated Daily row-detail pagination',async()=>{
 const env={WOW_V17_BACKEND_URL:'https://backend.example',WOW_ACTION_API_KEY:'synthetic'};
 await transport('/v17/daily-snapshot-run/result-1/rows?offset=100&limit=25',{env,fetchImpl:async(url,opts)=>{
  assert.equal(url.href,'https://backend.example/v17/daily-snapshot-run/result-1/rows?offset=100&limit=25');
  assert.equal(opts.redirect,'error');assert.equal(opts.headers.Authorization,'Bearer synthetic');
  return {ok:true,json:async()=>({can_execute:false})};
 }});
 for(const path of ['/v17/daily-snapshot-run/result-1/rows?offset=-1&limit=25','/v17/daily-snapshot-run/result-1/rows?offset=0&limit=250','/v17/daily-snapshot-run/result-1/rows?limit=25','/v17/daily-snapshot-run/result-1/rows?offset=0&limit=25&extra=1']){
  await assert.rejects(transport(path,{env,fetchImpl:async()=>assert.fail('unapproved detail route reached fetch')}),/NATIVE_ROUTE_NOT_ALLOWED/);
 }
});
test('compact Daily scan retrieves and identity-checks full row detail before scoring candidates',async()=>{
 const calls=[];
 const native=async(path,opts)=>{
  calls.push([path,opts]);
  if(path.endsWith('scan-1'))return {run_id:'scan-1',run_status:'COMPLETED',result_run_id:'result1',result:compactResult};
  if(path.includes('/rows?'))return {run_id:'result1',status:'OK',rows:[{run_id:'result1',row_index:0,lane:'PROPS',row_status:'COMPLETED',identity:row.identity,detail:row}],next_offset:null};
  return {reconciliation_pass:true,rows:receipts};
 };
 const r=await scanOperation('GET','/v1/extension/scans/scan-1',null,{native,now});
 assert.equal(r.candidates.length,2);
 assert.ok(calls.some(([path])=>path==='/v17/daily-snapshot-run/result1/rows?offset=0&limit=25'));
});
test('compact Daily scan refuses candidate extraction when row detail is unavailable',async()=>{
 const unavailable={...compactResult,row_detail_retrieval:{mode:'PAGED',detail_available:false,rows_available:1}};
 const native=async(path)=>path.endsWith('scan-1')?{run_id:'scan-1',run_status:'COMPLETED',result_run_id:'result1',result:unavailable}:assert.fail('must not call receipt lookup without full row detail');
 await assert.rejects(scanOperation('GET','/v1/extension/scans/scan-1',null,{native,now}),/NATIVE_DAILY_ROW_DETAIL_UNAVAILABLE/);
});


test('verified scoped candidates are emitted unchanged only after native scope reconciliation',async()=>{
 const day='2026-12-20',zone='America/Chicago',manifestHash='a'.repeat(64);
 const scopedRow={...row,identity:{...row.identity,source_snapshot_id:'snapshot:nba:1'}};
 const root={...result,run_id:'root-result',requested_slate_date:day,requested_timezone:zone,rows:[],reconciliation:{balanced:true,rows_in:0},lane_reconciliation:{PROPS:{canonical_sport_coverage:{balanced:true,eligible_rows:1,by_sport:{NBA:{eligible_rows:1}}}}}};
 const child={...compactResult,run_id:'child-result',requested_slate_date:day,requested_timezone:zone,
  prop_scope_receipt:{status:'PAGE_RECONCILED',page_reconciled:true,sport:'NBA',requested_slate_date:day,requested_timezone:zone,manifest_hash:manifestHash,scope_eligible_rows:1,offset:0,limit:12,selected_rows:1,selected_snapshot_ids:['snapshot:nba:1'],next_offset:null,full_board_claim_allowed:false,can_execute:false},
  row_detail_persistence:{detail_available:true,rows_persisted:1}};
 const native=async(path,opts)=>{
  if(path.endsWith('/root'))return {run_id:'root',run_status:'COMPLETED',result_run_id:root.run_id,result:root};
  if(path.endsWith('-submit')){assert.deepEqual(opts.body.prop_scope,{sport:'NBA',offset:0});return {run_id:'child',run_status:'QUEUED'};}
  if(path.endsWith('/child'))return {run_id:'child',run_status:'COMPLETED',result_run_id:child.run_id,result:child};
  if(path.includes('/rows?'))return {run_id:child.run_id,status:'OK',rows:[{run_id:child.run_id,row_index:0,lane:'PROPS',row_status:'COMPLETED',detail:scopedRow}],next_offset:null};
  if(path.endsWith('/lookup'))return {reconciliation_pass:true,rows:receipts};
  assert.fail(path);
 };
 const scan=await scanOperation('GET','/v1/extension/scans/root',null,{native,now,scopeState:new Map()});
 assert.equal(scan.run_status,'COMPLETED');
 assert.equal(scan.candidates.length,2);
 assert.equal(scan.candidates[0].probability,.71);
 assert.equal(scan.candidates[0].calibrated_lower_bound,.62);
 assert.equal(scan.candidates[0].receipt_verified,true);
 assert.equal(scan.candidates[0].market_offer_verified,false);
 assert.equal(scan.scope_coverage.full_board_claim_allowed,false);
 assert.deepEqual(scan.slips,[]);
});
