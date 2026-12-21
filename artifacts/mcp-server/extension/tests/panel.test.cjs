const {test}=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),E=require('../evidence_engine.js');
const source=fs.readFileSync(path.join(__dirname,'../sidepanel.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'../sidepanel.html'),'utf8');
const ids=new Set([...html.matchAll(/id="([^"]+)"/g)].map(m=>m[1]));
class El{
 constructor(tag,txt='',attrs={},children=[]){this.tagName=tag.toUpperCase();this.txt=txt;this.attrs=attrs;this.children=children;children.forEach(c=>c.parentElement=this);this.style={};this.listeners={};this.value='';this.options=[];}
 get innerText(){return [this.txt,...this.children.map(c=>c.innerText)].filter(Boolean).join(' ');}
 get textContent(){return this.innerText;}
 set textContent(v){this.txt=String(v);this.children=[];}
 getAttribute(k){return this.attrs[k]??null;} hasAttribute(k){return Object.hasOwn(this.attrs,k);}
 getBoundingClientRect(){return {width:this.attrs.hidden?0:100,height:this.attrs.hidden?0:20};}
 getClientRects(){return this.attrs.hidden?[]:[1];}
 closest(sel){if(sel.includes('[hidden]')){let el=this;while(el){if(el.attrs.hidden||el.attrs['aria-hidden']==='true')return el;el=el.parentElement;}}return null;}
 contains(other){return this===other||this.children.some(c=>c.contains(other));}
 matches(sel){return sel.split(',').some(x=>{x=x.trim();const tag=x.match(/^[a-z]+/i)?.[0];if(tag&&this.tagName!==tag.toUpperCase())return false;for(const m of x.matchAll(/\[([\w-]+)(?:([*^]?=)['"]([^'"]+)['"])?\]/g)){const v=this.attrs[m[1]];if(v===undefined)return false;if(m[2]==='='&&v!==m[3])return false;if(m[2]==='^='&&!String(v).startsWith(m[3]))return false;if(m[2]==='*='&&!String(v).includes(m[3]))return false;}return !!tag;});}
 querySelectorAll(sel){const out=[];for(const c of this.children){if(c.matches(sel))out.push(c);out.push(...c.querySelectorAll(sel));}return out;}
 querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
 addEventListener(name,cb){this.listeners[name]=cb;}
 appendChild(el){this.children.push(el);el.parentElement=this;}
}
function fixture({book='PrizePicks',line='5.5',directions='More Less',secondBook=null,hiddenBook=null,chartLine=null,duplicateHistory=false,offerText=null,host='https://propsmadness.com'}={}){
 const threshold=chartLine??Number(line.replace('+',''));let values=[threshold+1,threshold+2,threshold-1];
 const card=new El('button',offerText??(line+' Pts '+directions+' Standard Full Game'),{},book?[new El('img','',{alt:book})]:[]);
 const header=new El('div','',{},[new El('span','Synthetic Player'),new El('p','HIT RATE'),card,...(secondBook?[new El('button',line+' Pts O-110 U-110',{},[new El('img','',{alt:secondBook})])]:[]),...(hiddenBook?[new El('button',line+' Pts O-110 U-110',{hidden:true},[new El('img','',{alt:hiddenBook})])]:[])]);
 const chart=new El('svg','',{role:'img','aria-label':'Bar chart of Synthetic Player Player Points by game. 3 games against a line of '+threshold+' 2 over 1 under'});
 function tr(cells){const row=new El('tr','',{},cells.map(c=>new El('td',String(c))));row.cells=row.children;return row}
 const table=new El('table','',{},[tr(['Date','Opponent','Result','Line','Over or Under']),...values.map((v,j)=>tr([duplicateHistory?'Dec 1':'Dec '+(j+1),'BOS',v,threshold,v>threshold?'over':'under']))]);table.rows=table.children;table.caption=new El('caption','Game-by-game detail for the chart above');
 const body=new El('body','',{},[header,chart,table]);
 const form=Object.fromEntries([...ids].map(id=>[id,new El('input')]));form.targetPlatform.value='PrizePicks';form.dLeague.value='NBA';form.passType.value='FINAL';form.fSide.options=[{value:''},{value:'MORE'},{value:'LESS'}];
 const url=host+'/nba?player=123&market=player-points',location=new URL(url);
 const document={getElementById:id=>form[id]??null,querySelectorAll:sel=>body.querySelectorAll(sel),createElement:tag=>new El(tag)};
 const chrome={storage:{local:{get:async()=>({}),set:async()=>{}}},tabs:{},scripting:{}};
 const sandbox={document,location,window:{WowEvidenceEngine:E,location},chrome,URL,URLSearchParams,Date,Intl,console,Map,Set,Object,Number,JSON,RegExp,Array,String,Promise,setTimeout,clearTimeout,getComputedStyle:el=>({visibility:el.attrs.hidden?'hidden':'visible',display:el.attrs.hidden?'none':'block'})};
 // Test-only instrumentation of pure/local functions from the actual shipped source.
 const instrumented=source.replace(/\}\)\(\);\s*$/,'window.__tests={scanPropsMadnessDom,sameProp,sideNumbers,queueFrom,gameStatus,currentCandidateMatches,allowed,navigationMatches,normalizeWowCandidate,validateWowPackage};})();');
 vm.runInNewContext(instrumented,sandbox);return {f:sandbox.window.__tests,form,location};
}
const scan=opts=>{const {f}=fixture(opts);return f.scanPropsMadnessDom(E.PROVIDERS)};
test('actual side panel DOM capture correctly observes PrizePicks, not target default',()=>{const p=scan().player_breakdown;assert.equal(p.observed_platform,'PrizePicks');assert.equal(p.raw_line,'5.5');assert.equal(p.offer_verified,true);assert.deepEqual(Array.from(p.available_directions),['MORE','LESS']);assert.equal(p.period,'FULL_GAME')});
test('FanDuel is FanDuel even if panel defaults PrizePicks',()=>{const p=scan({book:'FanDuel',directions:'O-110 U-105'}).player_breakdown;assert.equal(p.observed_platform,'FanDuel');assert.equal(p.over_odds,-110);assert.equal(p.under_odds,-105)});
test('comparison table/multiple providers is ambiguous',()=>{const p=scan({secondBook:'FanDuel'}).player_breakdown;assert.equal(p.offer_verified,false);assert.equal(p.observed_platform,null)});
test('hidden prior provider excluded from scoped markers',()=>assert.equal(scan({hiddenBook:'FanDuel'}).player_breakdown.observed_platform,'PrizePicks'));
test('no provider not silently PrizePicks',()=>{const p=scan({book:null}).player_breakdown;assert.equal(p.observed_platform,null);assert.equal(p.offer_verified,false)});
test('one-sided at-least literal preserves operator, no LESS fabricated',()=>{const p=scan({line:'7+',directions:'More'}).player_breakdown;assert.equal(p.raw_line,'7+');assert.deepEqual(Array.from(p.available_directions),['MORE'])});
test('chart/offer line mismatch cannot be evaluated',()=>assert.equal(scan({line:'6.5',chartLine:5.5}).player_breakdown.offer_verified,false));
test('locked state and missing sides are not offers',()=>{assert.equal(scan({directions:'More Locked'}).player_breakdown.offer_verified,false);assert.equal(scan({directions:'O N/A U N/A'}).player_breakdown.offer_verified,false)});
test('duplicate history IDs are not allowed into verified cohort',()=>assert.equal(scan({duplicateHistory:true}).player_breakdown.chart_records,null));
test('off-origin lookalike denied before extraction',()=>assert.equal(scan({host:'https://propsmadness.com.evil.test'}).ok,false));
test('navigation target origin and exact selection checked',()=>{const {f}=fixture();assert.equal(f.allowed('https://propsmadness.com.evil.test/nba'),false);assert.equal(f.navigationMatches('https://propsmadness.com/nba?player=2','https://propsmadness.com/nba?player=1'),false)});
test('sameProp rejects stale changed line, provider and odds',()=>{const {f}=fixture();const a=scan().player_breakdown;assert.equal(f.sameProp(a,{...a,raw_line:'6.5'}),false);assert.equal(f.sameProp(a,{...a,observed_platform:'FanDuel'}),false);assert.equal(f.sameProp(a,{...a,over_odds:-220}),false)});
test('sideNumbers refuses unoffered direction',()=>{const {f}=fixture();const p=scan({line:'7+',directions:'More'}).player_breakdown;assert.equal(f.sideNumbers(p,'LESS').hits_with_low_min,undefined)});
test('raw board line change not silently replaced',()=>{const {f}=fixture(),p=scan().player_breakdown;const item={player:p.player,league:p.league,stat_type:p.stat_type,url:'https://propsmadness.com/nba?player=123&market=player-points',board_line_hint:'6.5'};assert.equal(f.currentCandidateMatches(item,p),false)});
test('queue preserves different lines/events and records duplicate occurrences',()=>{const {f}=fixture(),a={league:'NBA',player:'X',stat_type:'POINTS',board_line_hint:'5.5',event_key:'one',url:'https://propsmadness.com/nba?player=123&market=player-points'};const r=f.queueFrom([a,a,{...a,board_line_hint:'6.5'},{...a,event_key:'two'}],1);assert.equal(r.items.length,3);assert.equal(r.duplicates,1);assert.equal(r.items[0].source_occurrences,2);assert.equal(r.items[1].evalStatus,'DEFERRED_BATCH_LIMIT')});
test('unknown kickoff not interpreted as pregame',()=>{const {f}=fixture();assert.equal(f.gameStatus('BOS maybe tonight'), 'UNKNOWN')});
test('all actual panel DOM references exist and scripts local',()=>{for(const m of source.matchAll(/\$\(["']([^"']+)["']\)/g))assert.ok(ids.has(m[1]),m[1]);for(const m of html.matchAll(/<script src="([^"]+)"/g))assert.ok(fs.existsSync(path.join(__dirname,'..',m[1])));assert.doesNotMatch(html,/https?:\/\/.*<\/script>/)});
test('decorative More Odds copy is not an offered direction',()=>{const p=scan({directions:'More Odds'}).player_breakdown;assert.equal(p.offer_verified,false)});
test('manifest remains MV3 and least-scoped; no new privileges or remote scripts',()=>{const m=JSON.parse(fs.readFileSync(path.join(__dirname,'../manifest.json')));assert.equal(m.manifest_version,3);assert.equal(m.version,'3.3.3');assert.deepEqual(m.permissions,['sidePanel','activeTab','scripting','storage','identity']);assert.deepEqual(m.host_permissions,['https://propsmadness.com/*','https://www.propsmadness.com/*','https://site.api.espn.com/*','https://wow-v17-mcp-candidate-0979556.onrender.com/*']);assert.ok(!m.content_security_policy.extension_pages.includes('unsafe-eval'));for(const f of [m.background.service_worker,m.side_panel.default_path])assert.ok(fs.existsSync(path.join(__dirname,'..',f)))});


test('WOW-first intake validates receipt, model identity, probability and slip membership',()=>{
 const {f}=fixture();const a={candidate_id:'c1',player:'Synthetic Player',league:'NBA',market:'POINTS',exact_line:'5.5',direction:'MORE',score_receipt_id:'receipt-123',model_id:'nba-points-v17',probability:0.71,rank_eligible:true,display_authorized:true};
 const b={...a,candidate_id:'c2',player:'Second Player',direction:'LESS',prediction_id:'receipt-456'};
 const pkg={schema:'wow.pm.candidate-package.v1',governance:{can_execute:false},candidates:[a,b],slips:[{slip_id:'slip-1',rank:1,candidate_ids:['c1','c2'],rank_eligible:true,display_authorized:true}]};
 const validated=f.validateWowPackage(pkg);assert.equal(validated.rows.length,2);assert.equal(validated.slips.length,1);assert.equal(validated.rows[0].source,'WOW_MODEL');assert.equal(validated.rows[0].wow.score_receipt_id,'receipt-123');assert.equal(validated.rows[0].wow.probability,0.71);assert.equal(validated.rows[0].direction,'MORE');assert.deepEqual(Array.from(validated.rows[0].slip_ids),['slip-1']);
});
test('WOW-first intake rejects missing receipt or non-authorized model rows',()=>{
 const {f}=fixture();const base={candidate_id:'c1',player:'Synthetic Player',league:'NBA',market:'POINTS',exact_line:'5.5',direction:'MORE',model_id:'nba-points-v17',probability:0.71,rank_eligible:true,display_authorized:true};
 const second={...base,candidate_id:'c2',player:'Second Player',direction:'LESS',score_receipt_id:'r2'};const slip={slip_id:'s1',rank:1,candidate_ids:['c1','c2'],rank_eligible:true,display_authorized:true};
 assert.throws(()=>f.validateWowPackage({schema:'wow.pm.candidate-package.v1',governance:{can_execute:false},candidates:[base,second],slips:[slip]}),/receipt/);
 assert.throws(()=>f.validateWowPackage({schema:'wow.pm.candidate-package.v1',governance:{can_execute:false},candidates:[{...base,score_receipt_id:'r1',rank_eligible:false},second],slips:[slip]}),/rank-eligible/);
});
test('WOW-first intake rejects execution-enabled or unspecified governance',()=>{
 const {f}=fixture();const a={candidate_id:'c1',player:'X',league:'NBA',market:'POINTS',exact_line:'5.5',direction:'MORE',score_receipt_id:'r1',model_id:'m1',probability:.6,rank_eligible:true,display_authorized:true};const b={...a,candidate_id:'c2',player:'Y',score_receipt_id:'r2'};const slip={slip_id:'s1',rank:1,candidate_ids:['c1','c2'],rank_eligible:true,display_authorized:true};
 assert.throws(()=>f.validateWowPackage({schema:'wow.pm.candidate-package.v1',governance:{can_execute:true},candidates:[a,b],slips:[slip]}),/can_execute=false/);
 assert.throws(()=>f.validateWowPackage({schema:'wow.pm.candidate-package.v1',candidates:[a,b],slips:[slip]}),/can_execute=false/);
});
test('WOW-first verification package is one league per batch',()=>{
 const {f}=fixture();const c={candidate_id:'c1',player:'X',market:'POINTS',exact_line:'5.5',direction:'MORE',score_receipt_id:'r1',model_id:'m1',probability:.6,rank_eligible:true,display_authorized:true};const d={...c,candidate_id:'c2',player:'Y',score_receipt_id:'r2',league:'NFL'};
 assert.throws(()=>f.validateWowPackage({schema:'wow.pm.candidate-package.v1',governance:{can_execute:false},candidates:[{...c,league:'NBA'},d],slips:[{slip_id:'s1',rank:1,candidate_ids:['c1','c2'],rank_eligible:true,display_authorized:true}]}),/one league/);
});
test('WOW-first package rejects slips with unknown candidate references',()=>{
 const {f}=fixture();const c={candidate_id:'c1',player:'X',league:'NBA',market:'POINTS',exact_line:'5.5',direction:'MORE',score_receipt_id:'r1',model_id:'m1',probability:.6,rank_eligible:true,display_authorized:true};
 assert.throws(()=>f.validateWowPackage({schema:'wow.pm.candidate-package.v1',governance:{can_execute:false},candidates:[c],slips:[{slip_id:'s1',rank:1,candidate_ids:['c1','missing'],rank_eligible:true,display_authorized:true}]}),/unknown candidate_id/);
});
test('WOW candidate queue preserves MORE and LESS as distinct model rows',()=>{
 const {f}=fixture();const base={source:'WOW_MODEL',player:'X',league:'NBA',stat_type:'POINTS',raw_line:'5.5',board_line_hint:'5.5',event_key:'evt1',url:'https://propsmadness.com/nba?player=123&market=player-points'};
 const q=f.queueFrom([{...base,direction:'MORE'},{...base,direction:'LESS'}],10);assert.equal(q.items.length,2);
});
test('WOW-first intake controls are present and PM evidence handoff is explicit',()=>{
 assert.ok(ids.has('wowImportJson'));assert.ok(ids.has('btnImportWow'));assert.ok(ids.has('btnExportHandoff'));
 assert.match(html,/WOW-First Candidate Intake/);assert.match(html,/Import WOW Candidates/);assert.match(html,/Export PM Evidence to WOW/);
});

test('v3.1 exposes one-click all-sports workflow and PM four-sport boundary',()=>{
 assert.match(html,/id="btnOneClickScan"/);
 assert.match(html,/NFL · NBA · WNBA · MLB/);
 assert.match(html,/Every other model-supported sport/);
 assert.doesNotMatch(source,/wow_v17_daily_candidate_package/);
 assert.match(source,/WowScanClient.run/);
});

test('one-click WOW scan transfers native candidates into the PM queue and verifies all four PM sports',()=>{
 assert.match(source,/function wowCandidateToQueue\(c,index\)/);
 assert.match(source,/receipt_verified!==true/);
 assert.match(source,/for\(const league of \['NFL','NBA','WNBA','MLB'\]\)/);
 assert.match(source,/verifyLeagueQueue\(league\)/);
 assert.match(source,/WOW_ONLY_PM_UNSUPPORTED/);
 assert.match(source,/candidateQueue=scan\.candidates\.map\(wowCandidateToQueue\)/);
});
test('PropsMadness navigation and DOM parser cover NFL NBA WNBA MLB only',()=>{
 assert.ok(source.includes('nba|nfl|wnba|mlb'));
 assert.match(source,/WNBA:/);
 assert.match(source,/MLB:/);
});
test('Auto-Verify queue is isolated by selected league to prevent cross-sport navigation',()=>{
 assert.match(source,/candidateQueue\.filter\(x=>!x\.processed&&x\.league===league\)/);
});

test('automatic league verification fails closed on a stalled queue instead of looping forever',()=>{
 assert.match(source,/PROPSMADNESS_VERIFICATION_NO_PROGRESS_/);
 assert.match(source,/const before=candidateQueue\.filter/);
 assert.match(source,/const after=candidateQueue\.filter/);
});

test('native scan renderer exposes model slip status and all-leg PM evidence state',()=>{
  assert.match(source,/Model slip proposals:/);
  assert.match(source,/PM_EVIDENCE_BACKED/);
  assert.match(source,/SLIP PROPOSAL HOLDS/);
});


test('all-leg PM backing requires a fresh exact event/player/market/period crosswalk',()=>{
 const evidenceSource=fs.readFileSync(path.join(__dirname,'../evidence_engine.js'),'utf8');
 assert.match(source,/function pmEvidenceBacked/);
 assert.match(evidenceSource,/source_capture_at_utc/);
 assert.match(evidenceSource,/official_identity_verified===true/);
 assert.match(evidenceSource,/settlement_verified===true/);
 assert.match(source,/EXACT_OFFER_CAPTURED_UNRECONCILED/);
});

test('one-click progress consumes the scan client status string and native summary uses real newlines',()=>{
 assert.match(source,/progress:status=>\{st\.textContent='WOW scan: '\+String\(status\|\|'RUNNING'\)/);
 assert.match(source,/lines\.join\('\\n'\)/);
});

test('a new one-click scan clears a prior Stop request before league verification',()=>{
 assert.match(source,/if\(button\.disabled\)return;stopRequested=false;button\.disabled=true;/);
});
test('extension header identifies the shipped manifest version',()=>{
 assert.match(html,/PropsMadness Research V3\.3\.3 WOW-First/);
 assert.doesNotMatch(html,/V3\.3\.2/);
});
