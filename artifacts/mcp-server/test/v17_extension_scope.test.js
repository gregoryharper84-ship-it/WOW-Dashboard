import {test} from 'node:test';
import assert from 'node:assert/strict';
import {scanOperation} from '../src/extension_scan.mjs';

const hash='a'.repeat(64), date='2026-12-20', tz='America/Chicago';
const rows=(sport,offset,count)=>Array.from({length:count},(_,i)=>({
 lane:'PROPS', row_status:'HELD', can_execute:false,
 identity:{sport,source_snapshot_id:sport+'-'+String(offset+i)}, result:{outcomes:[]}
}));
function fixture({drift=false,duplicate=false,missingDetail=false,legacyFailedChild=false,nbaRows=15}={}){
 const requests=[], children=new Map(), root={run_id:'root-result',run_status:'COMPLETED',requested_slate_date:date,requested_timezone:tz,can_execute:false,
   rows:[],reconciliation:{balanced:true,rows_in:0},lane_reconciliation:{PROPS:{canonical_sport_coverage:{
    balanced:true,eligible_rows:nbaRows+1,by_sport:{NBA:{eligible_rows:nbaRows},NFL:{eligible_rows:1}}}}}};
 const native=async(path,options)=>{
  if(path.endsWith('/root'))return {run_id:'root',run_status:'COMPLETED',result_run_id:'root-result',result:root,can_execute:false};
  if(path.endsWith('/submit')||path.endsWith('-submit')){
   const b=options.body, scope=b.prop_scope;assert.ok(scope);assert.equal(b.max_props,12);assert.deepEqual(b.lanes,['PROPS']);
   requests.push(b); const id='child-'+scope.sport+'-'+scope.offset+'-'+requests.length;
   children.set(id,{scope,failLegacy:legacyFailedChild&&requests.length===1,failed:false});return {run_id:id,run_status:'QUEUED',can_execute:false};
  }
  const id=path.split('/').at(-1), childState=children.get(id), s=childState?.scope;
  assert.ok(s,'unexpected native path '+path);
  if(childState.failLegacy&&!childState.failed){childState.failed=true;return {run_id:id,run_status:'FAILED',last_error_code:'ASYNC_DAILY_WORKER_EXCEPTION:ValidationError',can_execute:false};}
  const eligible=s.sport==='NBA'?nbaRows:1, n=Math.min(eligible-s.offset,12), pageRows=rows(s.sport,s.offset,n);
  if(duplicate&&s.offset)pageRows[0].identity.source_snapshot_id=s.sport+'-0';
  const receipt={status:'PAGE_RECONCILED',page_reconciled:true,sport:s.sport,requested_slate_date:date,requested_timezone:tz,manifest_hash:drift&&s.offset?'b'.repeat(64):hash,scope_eligible_rows:eligible,offset:s.offset,limit:12,selected_rows:n,selected_snapshot_ids:pageRows.map(r=>r.identity.source_snapshot_id),next_offset:s.offset+n<eligible?s.offset+n:null,full_board_claim_allowed:false,can_execute:false};
  const result={run_id:id+'-result',requested_slate_date:date,requested_timezone:tz,run_status:'COMPLETED',can_execute:false,rows:pageRows,reconciliation:{balanced:true,rows_in:n},prop_scope_receipt:receipt,row_detail_persistence:{detail_available:!missingDetail,rows_persisted:missingDetail?0:n}};
  return {run_id:id,run_status:'COMPLETED',result_run_id:result.run_id,result,can_execute:false};
 };
 return {native,requests};
}
async function finish(f,scopeState=new Map()){
 let r;
 for(let i=0;i<40;i++){
  r=await scanOperation('GET','/v1/extension/scans/root',null,{native:f.native,scopeState,now:Date.parse(date+'T12:00:00Z')});
  if(r.run_status==='COMPLETED')break;
 }
 assert.equal(r.run_status,'COMPLETED');return r;
}
test('aggregate all nonempty canonical sports and pages, not external market coverage',async()=>{
 const f=fixture(), r=await finish(f);
 assert.deepEqual(f.requests.map(x=>[x.prop_scope.sport,x.prop_scope.offset]),[['NBA',0],['NBA',12],['NFL',0]]);
 assert.equal(f.requests[1].prop_scope.manifest_hash,hash);
 assert.equal(r.scope_coverage.by_sport.NBA.scored_rows,15);
 assert.equal(r.scope_coverage.by_sport.NFL.scored_rows,1);
 assert.equal(r.scope_coverage.by_sport.WNBA.status,'NOT_DISCOVERED_IN_CANONICAL_MANIFEST');
 assert.equal(r.scope_coverage.canonical_eligible_rows_reconciled,true);
 assert.equal(r.scope_coverage.full_board_claim_allowed,false);
 assert.equal(r.slips.length,0);
});
test('changed hash or repeated snapshot holds sport while unrelated sport still reconciles',async()=>{
 for(const options of [{drift:true},{duplicate:true}]){
  const f=fixture(options),r=await finish(f);
  assert.equal(r.scope_coverage.by_sport.NBA.status,'SCOPE_PAGE_INVALID');
  assert.equal(r.scope_coverage.by_sport.NFL.scored_rows,1);
  assert.equal(r.scope_coverage.canonical_eligible_rows_reconciled,false);
 }
});
test('restart uses deterministic native request identity',async()=>{
 const f=fixture(), a=await finish(f,new Map()), first=f.requests.map(x=>x.idempotency_key);
 f.requests.length=0;
 const b=await finish(f,new Map());
 assert.deepEqual(f.requests.map(x=>x.idempotency_key),first);
 assert.equal(a.scope_coverage.canonical_eligible_rows_reconciled,b.scope_coverage.canonical_eligible_rows_reconciled);
});
test('unavailable page-detail proof holds each sport, not a successful board',async()=>{
 const r=await finish(fixture({missingDetail:true}));
 assert.equal(r.scope_coverage.by_sport.NBA.status,'SCOPE_PAGE_INVALID');
 assert.equal(r.scope_coverage.by_sport.NFL.status,'SCOPE_PAGE_INVALID');
 assert.equal(r.scope_coverage.canonical_eligible_rows_reconciled,false);
 assert.equal(r.candidates.length,0);
});
test('progress is nonterminal and has no candidate handoff until all scoped terminal receipts',async()=>{
 const f=fixture(), scopeState=new Map(), opts={native:f.native,scopeState,now:Date.parse(date+'T12:00:00Z')};
 const first=await scanOperation('GET','/v1/extension/scans/root',null,opts);
 assert.equal(first.run_status,'RUNNING');
 assert.deepEqual(first.candidates,[]);
 assert.equal(first.scope_coverage.by_sport.NBA.scored_rows,12);
 const second=await scanOperation('GET','/v1/extension/scans/root',null,opts);
 assert.equal(second.run_status,'RUNNING');
 assert.equal(second.scope_coverage.by_sport.NBA.status,'CANONICAL_SCOPE_RECONCILED');
 assert.equal(second.scope_coverage.by_sport.NFL.status,'PENDING');
});
test('page budget fails closed without unbounded submissions or a full-board claim',async()=>{
 const f=fixture({nbaRows:400}),r=await finish(f);
 assert.equal(f.requests.length,32);
 assert.equal(r.scope_coverage.by_sport.NBA.scored_rows,384);
 assert.equal(r.scope_coverage.by_sport.NBA.status,'SCOPE_PAGE_BUDGET_EXCEEDED');
 assert.equal(r.scope_coverage.by_sport.NFL.status,'SCOPE_PAGE_BUDGET_EXCEEDED');
 assert.equal(r.scope_coverage.optimizer_allowed,false);
 assert.equal(r.scope_coverage.canonical_eligible_rows_reconciled,false);
});


test('optimizer admission exposes missing acquisition, WNBA source, and external board receipts',async()=>{
 const r=await finish(fixture());
 assert.equal(r.scope_coverage.optimizer_allowed,false);
 assert.ok(r.scope_coverage.admission_blockers.includes('CURRENT_PROP_ACQUISITION_RECEIPT_MISSING_OR_INCOMPLETE'));
 assert.ok(r.scope_coverage.admission_blockers.includes('PROPSMADNESS_SOURCE_ACQUISITION_UNAVAILABLE:WNBA'));
 assert.ok(r.scope_coverage.admission_blockers.includes('EXTERNAL_BOARD_COVERAGE_RECEIPT_REQUIRED'));
 assert.equal(r.scope_coverage.current_acquisition.complete,false);
 assert.deepEqual(r.scope_coverage.current_acquisition.missing_pm_sports,['WNBA']);
});


test('failed legacy-worker scoped child is replaced once with a fresh idempotency identity',async()=>{
 const f=fixture({legacyFailedChild:true}),r=await finish(f);
 const nbaFirst=f.requests.filter(x=>x.prop_scope.sport==='NBA'&&x.prop_scope.offset===0);
 assert.equal(nbaFirst.length,2);
 assert.notEqual(nbaFirst[0].idempotency_key,nbaFirst[1].idempotency_key);
 assert.equal(r.scope_coverage.by_sport.NBA.scored_rows,15);
 assert.equal(r.scope_coverage.by_sport.NBA.child_replacements,1);
 assert.equal(r.scope_coverage.by_sport.NBA.status,'CANONICAL_SCOPE_RECONCILED');
 assert.equal(r.scope_coverage.by_sport.NFL.scored_rows,1);
 assert.equal(r.scope_coverage.canonical_eligible_rows_reconciled,true);
 assert.equal(r.scope_coverage.full_board_claim_allowed,false);
});
