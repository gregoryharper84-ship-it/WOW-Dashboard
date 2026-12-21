// WOW V17 V3.1 — local evidence only, never fitted probability or execution.
(function(root,factory){if(typeof module==='object'&&module.exports)module.exports=factory();else root.WowEvidenceEngine=factory();})(typeof self!=='undefined'?self:this,function(){
'use strict';
const GOVERNANCE=Object.freeze({version:'V3.1',can_execute:false,terminal_authority:'V17_TERMINAL_REDUCER',research_only:true,DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS:true,wow_fitted_model_coverage:'RUNTIME_NOT_QUERIED',threshold_lock_min_settled:100});
const PROVIDERS=Object.freeze({'prizepicks':'PrizePicks','prize picks':'PrizePicks','underdog':'Underdog','underdog fantasy':'Underdog','sleeper':'Sleeper','fanduel':'FanDuel','fan duel':'FanDuel','draftkings':'DraftKings','draft kings':'DraftKings','betmgm':'BetMGM','caesars':'Caesars','pinnacle':'Pinnacle','bet365':'bet365','fanatics':'Fanatics','betonline':'BetOnline','betrivers':'BetRivers','bet rivers':'BetRivers'});
const t=v=>typeof v==='string'?v.trim():'', present=v=>t(v).length>0;
const num=v=>v!==null&&v!==undefined&&(typeof v==='number'||(typeof v==='string'&&v.trim()))&&Number.isFinite(Number(v))?Number(v):null;
const platform=v=>Object.hasOwn(PROVIDERS,t(v).toLowerCase())?PROVIDERS[t(v).toLowerCase()]:null;
const strictSide=s=>s==='MORE'||s==='LESS';
const validCount=(h,g)=>Number.isInteger(num(h))&&Number.isInteger(num(g))&&num(g)>0&&num(h)>=0&&num(h)<=num(g);
const validTimestamp=v=>typeof v==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?Z$/.test(v)&&Number.isFinite(Date.parse(v))&&new Date(Date.parse(v)).toISOString().slice(0,19)===v.slice(0,19);
const fresh=(v,now,max)=>validTimestamp(v)&&Number.isFinite(now)&&Number.isFinite(max)&&max>=0&&now>=Date.parse(v)&&now-Date.parse(v)<=max;
function parseThreshold(raw,side){
 if(!strictSide(side)||!present(raw))return null;
 const m=t(raw).match(/^(>=|<=|>|<)?\s*(-?\d+(?:\.\d+)?)(\+)?$/);if(!m||(m[1]&&m[3]))return null;
 const line=Number(m[2]),op=m[3]?'>=':m[1]||(side==='MORE'?'>':'<');
 if(!Number.isFinite(line)||(side==='MORE'?!['>','>='].includes(op):!['<','<='].includes(op)))return null;
 return {line,operator:op,raw_line:t(raw)};
}
function supports(v,line,side,op){v=num(v);line=num(line);if(v===null||line===null||!strictSide(side))return false;return op==='>='?v>=line:op==='<='?v<=line:side==='MORE'?v>line:v<line;}
function americanToImplied(odds){const n=num(odds);return Number.isInteger(n)&&Math.abs(n)>=100?(n<0?Math.abs(n)/(Math.abs(n)+100):100/(n+100)):null;}
function removeVigTwoSided(over,under,q={}){
 const a=americanToImplied(over),b=americanToImplied(under),book=platform(q.book);
 const invalid=note=>({valid:false,over_novig:null,under_novig:null,vig_pct:null,note});
 if(!book||['PrizePicks','Underdog','Sleeper'].includes(book)||q.exact_pair_verified!==true||!present(q.event_id)||!present(q.player_id)||!present(q.stat_type)||!present(q.period)||!present(q.settlement_id)||num(q.line)===null||num(q.over_line)!==num(q.line)||num(q.under_line)!==num(q.line)||typeof q.push_possible!=='boolean'||!fresh(q.captured_at_utc,q.now_ms,q.max_age_ms))return invalid('Comparable current same-book/event/player/stat/period/line/settlement sportsbook quotes required. Pick’em offers are not sportsbook odds.');
 if(a===null||b===null)return invalid('Missing or invalid American odds.');
 return {valid:true,book,line:num(q.line),over_novig:a/(a+b),under_novig:b/(a+b),vig_pct:(a+b-1)*100,conditional_on_non_push:q.push_possible,note:'MARKET_NO_VIG_ONLY — not a fitted probability or EV.'};
}
function computeStressLine(exactLine,side,o={}){
 const line=num(exactLine),tick=num(o.tick);if(line===null||!strictSide(side)||tick===null||tick<=0||!['COUNT','CONTINUOUS'].includes(o.market_kind)||o.operator!==(side==='MORE'?'>':'<')||line<0)return null;
 const raw=line+(side==='MORE'?1:-1)*Math.max(1,Math.abs(line)*.10),scaled=raw/tick;
 const stressed=Number(((side==='MORE'?Math.ceil(scaled-1e-10):Math.floor(scaled+1e-10))*tick).toPrecision(14));
 if(stressed<0||!Number.isFinite(stressed)||(side==='MORE'?stressed<=line:stressed>=line))return null;
 return {shift:Math.abs(stressed-line),stressed_line:stressed,hypothetical:true,actual_offer:false};
}
function computeBreakEvenPerLeg(mult,legs,c){const m=num(mult),n=num(legs);return c?.all_or_nothing===true&&c?.includes_stake===true&&c?.equal_independent_marginals===true&&m!==null&&m>=1&&Number.isInteger(n)&&n>0?100*Math.pow(1/m,1/n):null;}
function formatHitsGames(h,g){return validCount(h,g)?num(h)+'/'+num(g)+' ('+(num(h)/num(g)*100).toFixed(1)+'%)':'N/A';}
function descriptiveCounts(records,raw,side,{tie_rule='UNKNOWN',line_override=null}={}){
 const p=parseThreshold(raw,side);if(!p||!Array.isArray(records))return null;
 const seen=new Set(),out={wins:0,losses:0,pushes:0,voids:0,missing:0,eligible:0,total:records.length},line=line_override===null?p.line:num(line_override);if(line===null)return null;
 for(const r of records){if(!present(r?.game_id)||seen.has(r.game_id))return null;seen.add(r.game_id);
  if(r.void===true){if(r.void_verified===true)out.voids++;else out.missing++;continue;}
  if(r.completed!==true||typeof r.value!=='number'||!Number.isFinite(r.value)){out.missing++;continue;}
  if(r.value===line&&['>','<'].includes(p.operator)){if(tie_rule==='PUSH'){out.pushes++;out.eligible++;}else if(tie_rule==='WIN'){out.wins++;out.eligible++;}else if(tie_rule==='LOSS'){out.losses++;out.eligible++;}else out.missing++;continue;}
  out.eligible++;out[supports(r.value,line,side,p.operator)?'wins':'losses']++;
 }
 return {...out,decided:out.wins+out.losses,evidence_only:true};
}
const blowoutRequired=(league,spread)=>league==='NBA'&&num(spread)!==null&&Math.abs(num(spread))>=9.5;
function marketKind(stat){return ['POINTS','ASSISTS','REBOUNDS','MADE_THREES','PASSING_ATTEMPTS','PASSING_COMPLETIONS','PASSING_YARDS','RUSHING_YARDS','RUSHING_ATTEMPTS','RECEIVING_YARDS','RECEPTIONS','PASSING_TOUCHDOWNS','INTERCEPTIONS'].includes(stat)?'COUNT':null;}
function evaluateCandidate(i={}){
 const league=t(i.league).toUpperCase(),pass=t(i.pass_type).toUpperCase(),side=t(i.side).toUpperCase(),stat=t(i.stat_type).toUpperCase(),observed=platform(i.observed_platform),target=platform(i.target_platform),line=num(i.exact_line),threshold=parseThreshold(i.raw_line,side),blockers=[],warnings=[];
 const now=Date.now(),captured=i.captured_at_utc,ttl=120000,event=t(i.event_status).toUpperCase(),injury=t(i.injury_status).toUpperCase(),spread=num(i.game_spread_abs),withLow=blowoutRequired(league,spread),min=league==='NFL'?6:12;
 const result={governance:GOVERNANCE,status:'RESEARCH_HOLD_STATUS',player:t(i.player)||'Unknown',team:t(i.team),opponent:t(i.opponent),league,platform:observed,observed_platform:observed,target_platform:target,stat_type:stat,period:t(i.period)||null,offer_type:t(i.offer_type)||null,exact_line:line,raw_line:present(i.raw_line)?t(i.raw_line):null,operator:threshold?.operator??null,side:strictSide(side)?side:null,available_directions:Array.isArray(i.available_directions)?i.available_directions.filter(strictSide):[],pass_type:pass,source_ref:t(i.source_ref)||null,profile_source_ref:t(i.profile_source_ref)||null,profile_capture_at_utc:validTimestamp(i.profile_capture_at_utc)?i.profile_capture_at_utc:null,source_occurrences:Number.isInteger(i.source_occurrences)?i.source_occurrences:1,snapshot_id:t(i.snapshot_id)||null,event_id:t(i.official_event_id)||null,player_id:t(i.official_player_id)||null,event_status:event||'UNKNOWN',injury_status:injury||'UNCONFIRMED',source_capture_at_utc:validTimestamp(captured)?captured:null,captured_at_utc:new Date(now).toISOString(),hits_with_low_min:formatHitsGames(i.hits_with_low_min,i.games_with_low_min),hits_without_low_min:formatHitsGames(i.hits_without_low_min,i.games_without_low_min),base_counts:i.base_counts||null,filtered_counts:i.filtered_counts||null,stress_counts:i.stress_counts||null,season_median:num(i.season_median),filtered_median:num(i.filtered_median),expected_workload:num(i.expected_workload),expected_workload_range:Array.isArray(i.expected_workload_range)?i.expected_workload_range:null,season_efficiency_rate:num(i.season_efficiency_rate),game_spread_abs:spread,blowout_minute_delta:num(i.blowout_minute_delta),blowout_group_n:num(i.blowout_group_n),non_blowout_group_n:num(i.non_blowout_group_n),filter_text:t(i.filter_text)||null,opportunity_notes:t(i.opportunity_notes)||null,lineup_notes:t(i.lineup_notes)||null,matchup_vote:t(i.matchup_vote)||'UNVERIFIED',counter_case:t(i.counter_case),kill_trigger:t(i.kill_trigger),volume_projection:null,stress_test:null,price_check_novig:null,market_status:'UNVERIFIED',blockers,warnings};
 const finish=status=>({...result,status});
 if(['FINAL','POSTPONED','CANCELED','WRONG_DATE'].includes(event)){blockers.push(event);return finish('EXCLUDED');}
 if(i.event_started===true||['LIVE','STARTED'].includes(event)||(validTimestamp(i.event_start_utc)&&Date.parse(i.event_start_utc)<=now)){blockers.push('Event no longer pregame.');return finish('EVENT_STARTED');}
 if(i.locked_free_preview===true)blockers.push('Locked or unavailable visible evidence; no paywall bypass.');
 if(i.hold_reason)blockers.push(t(i.hold_reason).slice(0,300));
 if(!present(i.player)||!['NBA','NFL','WNBA','MLB'].includes(league)||!present(stat)||!threshold||line!==threshold.line)blockers.push('Exact player, league, market, raw threshold and direction unresolved.');
 if(!observed||!target||observed!==target)blockers.push('Observed platform '+(observed||'UNKNOWN')+' does not verify target '+(target||'UNKNOWN')+'.');
 if(i.offer_verified!==true||!result.available_directions.includes(side))blockers.push('Exact visible offer/direction not bound to the captured player and market.');
 if(!result.period||!result.offer_type)blockers.push('Exact visible period or offer type unresolved; no default assumed.');
 if(!['EARLY','FINAL'].includes(pass))blockers.push('Pass unknown.');
 if(!['ACTIVE','CONFIRMED'].includes(injury)||event!=='PREGAME')blockers.push('Player availability or pregame status unconfirmed.');
 if(i.capture_bound!==true||!present(i.snapshot_id)||!present(i.source_ref)||!fresh(captured,now,ttl))blockers.push('Capture missing, stale, changed, or not bound to displayed selection (local 120-second TTL).');
 if(pass==='FINAL'&&i.final_refresh_verified!==true)blockers.push('FINAL offer/status refresh not verified.');
 for(const [h,g] of [[i.hits_with_low_min,i.games_with_low_min],[i.hits_without_low_min,i.games_without_low_min],[i.stress_test_hits,i.stress_test_games]]){
   const hn=num(h),gn=num(g);if((hn!==null&&(!Number.isInteger(hn)||hn<0))||(gn!==null&&(!Number.isInteger(gn)||gn<0))||(hn!==null&&gn!==null&&hn>gn))blockers.push('Impossible empirical hit/game count.');
 }
 if(blockers.length)return finish('RESEARCH_HOLD_STATUS');
 if(!i.settlement_verified)warnings.push('Official settlement identity not verified: descriptive research only.');
 if(!i.official_identity_verified||!result.event_id||!result.player_id)warnings.push('Official event/player crosswalk not verified; cannot be STRONG.');
 if(i.manual_override===true)warnings.push('Manual evidence edits unverified; cannot be STRONG.');
 if(i.role_confirmed!==true)warnings.push('Role/lineup impact not independently confirmed.');
 if(league==='NBA'&&spread===null)warnings.push('NBA spread unknown; blowout risk unverified.');
 if(withLow)warnings.push('NBA absolute spread >= 9.5: including-low-workload cohort controls.');
 const countOK=validCount(i.hits_with_low_min,i.games_with_low_min)&&validCount(i.hits_without_low_min,i.games_without_low_min)&&num(i.games_with_low_min)>=num(i.games_without_low_min)&&num(i.hits_with_low_min)>=num(i.hits_without_low_min)&&num(i.games_with_low_min)-num(i.hits_with_low_min)>=num(i.games_without_low_min)-num(i.hits_without_low_min);
 const activeGames=num(withLow?i.games_with_low_min:i.games_without_low_min),activeHits=num(withLow?i.hits_with_low_min:i.hits_without_low_min);
 const sampleOK=countOK&&activeGames>=min&&activeHits/activeGames>.5&&num(i.games_without_low_min)>=min&&num(i.hits_without_low_min)/num(i.games_without_low_min)>.5;
 if(!sampleOK)warnings.push('Missing, impossible, inconsistent, or insufficient sample counts / majority support.');
 const f=num(i.extra_filter_count),filtersOK=Number.isInteger(f)&&f>=0&&f<=2&&i.filter_precommitted===true&&i.cohort_verified===true;
 if(!filtersOK)warnings.push('Precommitted filter plan / matching cohort IDs unverified or >2 extra filters.');
 const mediansOK=supports(i.season_median,line,side,threshold.operator)&&supports(i.filtered_median,line,side,threshold.operator);
 if(!mediansOK)warnings.push('Both season and filtered medians must support side.');
 const work=num(i.expected_workload),rate=num(i.season_efficiency_rate);result.volume_projection=work!==null&&work>=0&&rate!==null&&rate>=0?Number((work*rate).toFixed(3)):null;
 const volumeOK=i.workload_verified===true&&supports(result.volume_projection,line,side,threshold.operator)&&i.downside_opportunity_support===true;
 if(!volumeOK)warnings.push('Market-specific workload, conversion and downside opportunity not verified.');
 result.stress_test=computeStressLine(line,side,{tick:i.stress_tick,operator:threshold.operator,market_kind:marketKind(stat)});
 const stressOK=!!result.stress_test&&validCount(i.stress_test_hits,i.stress_test_games)&&num(i.stress_test_games)===activeGames&&num(i.stress_test_hits)<=activeHits&&num(i.stress_test_hits)/activeGames>.5&&num(i.stress_line)===result.stress_test.stressed_line;
 if(!stressOK)warnings.push('Comparable adverse stress test on controlling cohort missing/inconsistent.');
 const blowoutOK=league!=='NBA'||(spread!==null&&(!withLow||(num(i.blowout_minute_delta)!==null&&Number.isInteger(num(i.blowout_group_n))&&num(i.blowout_group_n)>0&&Number.isInteger(num(i.non_blowout_group_n))&&num(i.non_blowout_group_n)>0&&i.blowout_evidence_verified===true)));
 if(!blowoutOK)warnings.push('Blowout split minute delta and group counts not verified.');
 const quote=i.sportsbook_quote||{};
 const sameQuoteIdentity=!!result.event_id&&!!result.player_id&&quote.event_id===result.event_id&&quote.player_id===result.player_id&&quote.stat_type===stat&&quote.period===result.period&&num(quote.line)===line&&present(i.settlement_id)&&quote.settlement_id===i.settlement_id;
 result.price_check_novig=removeVigTwoSided(i.over_odds,i.under_odds,{...quote,exact_pair_verified:sameQuoteIdentity&&quote.exact_pair_verified===true,now_ms:now,max_age_ms:ttl});
 const consensus=num(i.consensus_line);result.market_status=consensus!==null&&i.consensus_verified===true?(side==='MORE'?line<=consensus:line>=consensus)?'COMPARABLE_LINE_SUPPORTS_SIDE':'PRICE_CONCERN':'MARKET_EVIDENCE_UNVERIFIED';
 if(!result.price_check_novig.valid)warnings.push('No verified comparable two-sided sportsbook price; not a sporting-probability failure.');
 if(result.market_status==='PRICE_CONCERN')warnings.push('Target line worse than comparable consensus; exclude from market shortlist.');
 const adversarial=t(i.counter_case).length>=8&&t(i.kill_trigger).length>=4&&t(i.matchup_vote)!=='UNFAVORABLE';
 if(!adversarial)warnings.push('Countercase, kill trigger or matchup challenge incomplete.');
 if(pass==='EARLY')return finish('WATCH_EARLY');
 const qualify=sampleOK&&filtersOK&&mediansOK&&volumeOK&&stressOK&&blowoutOK&&adversarial&&i.official_identity_verified===true&&!!result.event_id&&!!result.player_id&&validTimestamp(i.event_start_utc)&&i.role_confirmed===true&&i.settlement_verified===true&&['FULL_GAME','FIRST_HALF','SECOND_HALF','FIRST_QUARTER','SECOND_QUARTER','THIRD_QUARTER','FOURTH_QUARTER'].includes(result.period)&&['STANDARD','GOBLIN','DEMON','OTHER_VERIFIED'].includes(result.offer_type)&&i.manual_override!==true;
 return finish(qualify?'STRONG':mediansOK||supports(result.volume_projection,line,side,threshold.operator)?'WATCH':'EXCLUDED');
}
function validatePmSlipEvidence(candidate,evidence,now=Date.now(),maxAge=120000){
 const freshAt=value=>{const t=Date.parse(value||'');return Number.isFinite(t)&&t<=now&&now-t<=maxAge;};
 if(!candidate||!evidence||evidence.capture_bound!==true||evidence.offer_verified!==true||
    evidence.event_status!=='PREGAME'||evidence.official_identity_verified!==true||
    evidence.settlement_verified!==true||!freshAt(evidence.captured_at_utc)||
    !candidate.official_event_id||!candidate.official_player_id||
    !Array.isArray(evidence.results)||!evidence.results.length)return false;
 return evidence.results.every(r=>r&&r.pm_research_status!=='RESEARCH_HOLD_STATUS'&&r.pm_research_status!=='EXCLUDED'&&
   r.official_identity_verified===true&&r.settlement_verified===true&&
   r.event_id===candidate.official_event_id&&r.player_id===candidate.official_player_id&&
   r.player===candidate.player&&r.league===candidate.league&&r.stat_type===candidate.stat_type&&
   Number(r.exact_line)===Number(candidate.raw_line)&&r.side===candidate.direction&&
   r.period===candidate.period&&r.offer_type===candidate.offer_type&&freshAt(r.source_capture_at_utc));
}
function validateSlip(){return {valid:false,status:'NO_SLIP',break_even_per_leg_pct:null,errors:['No governed joint outcomes, exact payout and correlation acceptance in this research extension.'],warnings:[],can_execute:false};}
function canonicalKey(x){return JSON.stringify([x.league,x.event_id||x.official_event_id||x.event_key||null,x.player_id||x.official_player_id||x.page_player_id||t(x.player),x.stat_type,x.period||null,x.raw_line||null,x.side||null,x.observed_platform||null,x.offer_type||null]);}
return {GOVERNANCE,PROVIDERS,platform,num,parseThreshold,americanToImplied,removeVigTwoSided,computeStressLine,computeBreakEvenPerLeg,formatHitsGames,descriptiveCounts,evaluateCandidate,validateSlip,validatePmSlipEvidence,blowoutRequired,marketKind,canonicalKey,validCount};
});
