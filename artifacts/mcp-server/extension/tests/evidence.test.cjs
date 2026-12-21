const {test}=require('node:test'),assert=require('node:assert/strict'),E=require('../evidence_engine.js');
const fixture=()=>({league:'NBA',player:'Synthetic Player',stat_type:'POINTS',raw_line:'10.5',exact_line:10.5,side:'MORE',available_directions:['MORE','LESS'],offer_type:'STANDARD',period:'FULL_GAME',observed_platform:'PrizePicks',target_platform:'PrizePicks',pass_type:'FINAL',offer_verified:true,injury_status:'ACTIVE',event_status:'PREGAME',capture_bound:true,snapshot_id:'fixture',source_ref:'https://propsmadness.com/nba?player=1&market=player-points',captured_at_utc:new Date().toISOString(),final_refresh_verified:true,game_spread_abs:5,hits_with_low_min:15,games_with_low_min:20,hits_without_low_min:12,games_without_low_min:15,season_median:15,filtered_median:16,expected_workload:30,season_efficiency_rate:.5,extra_filter_count:1,filter_precommitted:true,cohort_verified:true,stress_tick:.5,stress_line:12,stress_test_hits:10,stress_test_games:15,counter_case:'Role shifts sharply against the side',kill_trigger:'Lineup change',matchup_vote:'NEUTRAL',role_confirmed:true,workload_verified:true,downside_opportunity_support:true,official_identity_verified:true,official_player_id:'fixture-player',official_event_id:'fixture-event',event_start_utc:new Date(Date.now()+3600000).toISOString(),settlement_verified:true,settlement_id:'fixture-settle'});
const run=p=>E.evaluateCandidate({...fixture(),...p});
test('only fully proven synthetic final can be STRONG research, never executable',()=>{const r=run({});assert.equal(r.status,'STRONG');assert.equal(r.governance.can_execute,false);assert.equal(r.governance.research_only,true);assert.equal(r.governance.wow_fitted_model_coverage,'RUNTIME_NOT_QUERIED')});
test('v3.0.4 impossible counts reproduction now holds',()=>assert.equal(run({hits_without_low_min:99,stress_test_hits:99,injury_status:undefined}).status,'RESEARCH_HOLD_STATUS'));
test('missing availability cannot default active',()=>assert.equal(run({injury_status:undefined}).status,'RESEARCH_HOLD_STATUS'));
test('platform missing or ambiguous never defaults',()=>{assert.equal(E.platform('PropsMadness PrizePicks'),null);assert.equal(run({observed_platform:undefined}).platform,null);assert.equal(run({observed_platform:'FanDuel'}).status,'RESEARCH_HOLD_STATUS')});
test('provider alias explicit only, inherited object fields rejected',()=>{assert.equal(E.platform('Prize Picks'),'PrizePicks');assert.equal(E.platform('constructor'),null)});
test('one-sided direction cannot be inferred',()=>assert.equal(run({available_directions:['MORE'],side:'LESS'}).status,'RESEARCH_HOLD_STATUS'));
test('raw threshold preserves 7+ comparator',()=>{assert.deepEqual(E.parseThreshold('7+','MORE'),{line:7,operator:'>=',raw_line:'7+'});assert.equal(E.parseThreshold('7+','LESS'),null);assert.equal(run({raw_line:'7+',exact_line:6.5}).status,'RESEARCH_HOLD_STATUS')});
test('unknown line/null is not zero',()=>{assert.equal(E.num(null),null);assert.equal(E.num(''),null);assert.equal(run({exact_line:null}).exact_line,null)});
test('EARLY cannot qualify STRONG',()=>assert.equal(run({pass_type:'EARLY'}).status,'WATCH_EARLY'));
test('unofficial identity limits to WATCH',()=>assert.equal(run({official_identity_verified:false}).status,'WATCH'));
test('manual edits cannot advance tier',()=>assert.equal(run({manual_override:true}).status,'WATCH'));
test('stale, future, malformed or missing source timestamp holds',()=>{for(const v of [new Date(Date.now()-121000).toISOString(),new Date(Date.now()+10000).toISOString(),'2026-02-30T00:00:00Z',null])assert.equal(run({captured_at_utc:v}).status,'RESEARCH_HOLD_STATUS')});
test('capture mismatch and missing final refresh hold',()=>{assert.equal(run({capture_bound:false}).status,'RESEARCH_HOLD_STATUS');assert.equal(run({final_refresh_verified:false}).status,'RESEARCH_HOLD_STATUS')});
test('started/final/postponed fail closed',()=>{assert.equal(run({event_status:'STARTED'}).status,'EVENT_STARTED');assert.equal(run({event_status:'FINAL'}).status,'EXCLUDED');assert.equal(run({event_status:'POSTPONED'}).status,'EXCLUDED')});
test('9.5 absolute NBA spread, not NFL, uses base and split requirement',()=>{assert.equal(E.blowoutRequired('NBA',-9.5),true);assert.equal(E.blowoutRequired('NBA',9),false);assert.equal(E.blowoutRequired('NFL',14),false);assert.equal(run({game_spread_abs:9.5}).status,'WATCH')});
test('unknown spread prevents STRONG NBA',()=>assert.equal(run({game_spread_abs:null}).status,'WATCH'));
test('zero workload distinguishes missing from zero; no false LESS support',()=>{assert.equal(run({expected_workload:0}).volume_projection,0);assert.equal(run({expected_workload:null}).volume_projection,null)});
test('filter counts >2, unknown cohort, and small sample cannot qualify',()=>{for(const p of [{extra_filter_count:3},{cohort_verified:false},{games_without_low_min:6,hits_without_low_min:5,stress_test_games:6,stress_test_hits:4}])assert.notEqual(run(p).status,'STRONG')});
test('stress must be adverse, exact and no more hits than base',()=>{assert.equal(run({stress_test_hits:13}).status,'WATCH');assert.equal(run({stress_line:9}).status,'WATCH');assert.equal(E.computeStressLine(10.5,'LESS',{tick:.5,operator:'<',market_kind:'COUNT'}).stressed_line,9)});
test('binary/compound/inclusive unsupported generic stress',()=>{assert.equal(E.computeStressLine(.5,'MORE',{tick:.5,operator:'>',market_kind:'BINARY'}),null);assert.equal(E.computeStressLine(7,'MORE',{tick:1,operator:'>=',market_kind:'COUNT'}),null)});
const rows=[{game_id:'1',completed:true,value:7},{game_id:'2',completed:true,value:6},{game_id:'3',completed:true,value:8},{game_id:'4',void:true,void_verified:true},{game_id:'5',completed:false,value:20}];
test('strict integer pushes and missing separate from losses',()=>{let c=E.descriptiveCounts(rows,'7','LESS',{tie_rule:'PUSH'});assert.deepEqual([c.wins,c.losses,c.pushes,c.voids,c.missing],[1,1,1,1,1])});
test('inclusive threshold treats equality as win',()=>assert.equal(E.descriptiveCounts(rows,'7+','MORE').wins,2));
test('unknown tie settlement not silently loss',()=>assert.equal(E.descriptiveCounts(rows,'7','MORE').missing,2));
test('duplicate or missing history ID fails closed',()=>{assert.equal(E.descriptiveCounts([rows[0],rows[0]],'7','MORE'),null);assert.equal(E.descriptiveCounts([{value:7,completed:true}],'7','MORE'),null)});
test('unverified void stays missing',()=>assert.equal(E.descriptiveCounts([{game_id:'A',void:true}],'7','MORE').missing,1));
test('invalid odds and hit counts do not become numeric evidence',()=>{for(const o of [-80,0,null,'',NaN])assert.equal(E.americanToImplied(o),null);assert.equal(E.formatHitsGames(13,12),'N/A');assert.equal(E.formatHitsGames(null,12),'N/A')});
const quote=()=>({book:'FanDuel',exact_pair_verified:true,event_id:'fixture-event',player_id:'fixture-player',stat_type:'POINTS',period:'FULL_GAME',settlement_id:'fixture-settle',line:10.5,over_line:10.5,under_line:10.5,push_possible:false,captured_at_utc:new Date().toISOString(),now_ms:Date.now(),max_age_ms:120000});
test('valid same sportsbook exact quote remains market-only',()=>{const q=E.removeVigTwoSided(-110,-110,quote());assert.equal(q.valid,true);assert.equal(q.over_novig,.5);assert.equal(q.calibrated_probability,undefined)});
test('wrong line, pickem, stale, missing one side no de-vig',()=>{for(const p of [{book:'PrizePicks'},{under_line:11.5},{captured_at_utc:'2020-01-01T00:00:00Z'}])assert.equal(E.removeVigTwoSided(-110,-110,{...quote(),...p}).valid,false);assert.equal(E.removeVigTwoSided(-110,null,quote()).valid,false)});
test('unrelated quote cannot attach price context',()=>assert.equal(run({over_odds:-110,under_odds:-110,sportsbook_quote:{...quote(),player_id:'other'}}).price_check_novig.valid,false));
test('market missing does not fabricate sporting failure or EV',()=>{const r=run({});assert.equal(r.status,'STRONG');assert.equal(r.market_status,'MARKET_EVIDENCE_UNVERIFIED');assert.equal(r.price_check_novig.valid,false)});
test('break-even formula only exact all-or-nothing benchmark; slip no execute',()=>{assert.equal(E.computeBreakEvenPerLeg(3,2),null);assert.ok(E.computeBreakEvenPerLeg(3,2,{all_or_nothing:true,includes_stake:true,equal_independent_marginals:true})>0);assert.equal(E.validateSlip().status,'NO_SLIP')});
test('unknown period and offer type cannot become a specific research selection',()=>{assert.equal(run({period:null}).status,'RESEARCH_HOLD_STATUS');assert.equal(run({offer_type:null}).status,'RESEARCH_HOLD_STATUS')});


for (const league of ['WNBA', 'MLB']) {
  test(league + ' exact visible pregame offer can be evaluated by the PM evidence engine', () => {
    const r = run({league, source_ref:'https://propsmadness.com/'+league.toLowerCase()+'?player=1&market=player-points'});
    assert.equal(r.status, 'STRONG');
    assert.equal(r.league, league);
    assert.equal(r.governance.can_execute, false);
  });
}


test('all-leg PM evidence requires fresh exact offer and official event/player/settlement identity',()=>{
 const now=Date.now(),stamp=new Date(now).toISOString();
 const candidate={official_event_id:'evt-1',official_player_id:'player-1',player:'Synthetic Player',league:'NBA',stat_type:'POINTS',raw_line:'10.5',direction:'MORE',period:'FULL_GAME',offer_type:'STANDARD'};
 const result={pm_research_status:'WATCH',official_identity_verified:true,settlement_verified:true,event_id:'evt-1',player_id:'player-1',player:'Synthetic Player',league:'NBA',stat_type:'POINTS',exact_line:10.5,side:'MORE',period:'FULL_GAME',offer_type:'STANDARD',source_capture_at_utc:stamp};
 const evidence={capture_bound:true,offer_verified:true,event_status:'PREGAME',official_identity_verified:true,settlement_verified:true,captured_at_utc:stamp,results:[result]};
 assert.equal(E.validatePmSlipEvidence(candidate,evidence,now),true);
 assert.equal(E.validatePmSlipEvidence(candidate,{...evidence,results:[{...result,player_id:'other'}]},now),false);
 assert.equal(E.validatePmSlipEvidence(candidate,{...evidence,results:[{...result,source_capture_at_utc:new Date(now-120001).toISOString()}]},now),false);
 assert.equal(E.validatePmSlipEvidence(candidate,{...evidence,results:[{...result,pm_research_status:'RESEARCH_HOLD_STATUS'}]},now),false);
});
