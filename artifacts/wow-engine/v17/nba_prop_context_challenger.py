"""Offline contextual P/R/A challenger; no registration, promotion or scoring writes.

The caller must independently authenticate receipts and source rights. Shape checks
here do not authenticate an upstream claim. Exact lines are used only to evaluate
the joint distribution, not as input to component regression. Whole-event splits
are chronological, with separate residual estimation and untouched testing.
"""
from collections.abc import Mapping
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import numpy as np

from .nba_scalar_fitted_candidate import COMPONENTS_BY_STAT

VERSION = 'NBA_CONTEXT_JOINT_RIDGE_RESEARCH_V1'
COMPONENTS = ('PTS', 'REB', 'AST')
_COMPONENT_INDEX = {'points': 0, 'rebounds': 1, 'assists': 2}
STATS = {stat: tuple(_COMPONENT_INDEX[c] for c in components)
         for stat, components in COMPONENTS_BY_STAT.items()}
FEATURE_NAMES = tuple(
    f'{window}.{field}' for window in ('L3','L5','L10','SEASON')
    for field in ('minutes','PTS_per_min','REB_per_min','AST_per_min','2PA','3PA','FTA','2P_pct','3P_pct','FT_pct')
) + ('possessions','margin','total','offensive_efficiency','defensive_efficiency',
     'projected_minutes','usage','touches','rest_days')

def utc(value):
    t = datetime.fromisoformat(value.replace('Z','+00:00'))
    if t.tzinfo is None or t.utcoffset() is None: raise ValueError('NAIVE_CLOCK')
    return t.astimezone(timezone.utc)

def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def numeric(value, *, signed=False):
    if isinstance(value,bool) or not isinstance(value,(float,int)) or not math.isfinite(value) or (not signed and value<0):
        raise ValueError('INVALID_FEATURE_VALUE')
    return float(value)

def vector(report):
    if report.get('can_execute') is not False or report.get('probability_publishable') is not False or report.get('rank_eligible') is not False:
        raise ValueError('AUTHORITY_CONFLICT')
    if report.get('version') != 'WOW-PROP-CONTEXT-001' or report.get('missing') != []:
        raise ValueError('CONTEXT_INCOMPLETE')
    values=[]
    for window in ('L3','L5','L10','SEASON'):
        w=report['windows'][window]; sh=w['shot_profile']; pm=w['per_minute']; m=sh['mean']
        values.extend([w['minutes_mean'],pm['PTS'],pm['REB'],pm['AST'],m['TWO_PA'],m['THREE_PA'],m['FTA'],sh['two_pt_pct'],sh['three_pt_pct'],sh['ft_pct']])
    c=report['context']; team=c['team_script']; opp=c['opponent_adjusted']; role=c['role_redistribution']
    values.extend([team['projected_possessions'],team['projected_margin'],team['projected_total'],opp['offensive_efficiency'],opp['defensive_efficiency'],role['projected_minutes'],role['usage'],role['touches'],c['schedule']['rest_days']])
    result=[numeric(v,signed=name=='margin') for name,v in zip(FEATURE_NAMES,values,strict=True)]
    if any(not 0 <= v <= 1 for name,v in zip(FEATURE_NAMES,result) if name.endswith('_pct')):
        raise ValueError('PERCENTAGE_OUT_OF_RANGE')
    if not 0 < result[FEATURE_NAMES.index('projected_minutes')] <= 70: raise ValueError('PROJECTED_MINUTES_INVALID')
    return result

def _row(r, *, fixture_mode):
    required=('event_id','player_id','stat_type','line','direction','event_start','as_of','settled_at','context','outcome','snapshot_sha256','outcome_sha256','evidence_class','offer_id','incumbent_probability','incumbent_receipt')
    if not all(k in r for k in required): raise ValueError('ROW_INCOMPLETE')
    allowed='SYNTHETIC_FIXTURE' if fixture_mode else 'AUTHENTIC_FROZEN_PREGAME_AND_OFFICIAL_FINAL'
    if r['evidence_class']!=allowed: raise ValueError('EVIDENCE_CLASS_MISMATCH')
    for key in ('snapshot_sha256','outcome_sha256'):
        s=r[key]
        if not isinstance(s,str) or len(s)!=64 or any(c not in '0123456789abcdef' for c in s): raise ValueError('RECEIPT_DIGEST_INVALID')
    if not fixture_mode and (r.get('independent_receipt_verification')!='PASS' or r.get('source_use_authorized') is not True): raise ValueError('SOURCE_ATTESTATION_REQUIRED')
    start,asof,settled=map(utc,(r['event_start'],r['as_of'],r['settled_at']))
    if not asof<start<settled: raise ValueError('INVALID_CHRONOLOGY')
    c=r['context']; line=numeric(r['line']); stat=r['stat_type']; direction=r['direction']
    if stat not in STATS or direction not in ('MORE','LESS') or line%1!=0.5: raise ValueError('EXACT_HALF_POINT_ROUTE_REQUIRED')
    if not r['offer_id'] or not r['event_id'] or not r['player_id']: raise ValueError('IDENTITY_INVALID')
    if (c.get('event_id')!=r['event_id'] or str(c.get('player_id'))!=str(r['player_id']) or c.get('stat_type')!=stat or float(c.get('exact_line'))!=line or utc(c['decision_as_of'])!=asof): raise ValueError('CONTEXT_IDENTITY_MISMATCH')
    x=vector(c); y=[numeric(r['outcome'][k]) for k in COMPONENTS]
    if any(not v.is_integer() for v in y): raise ValueError('OUTCOME_NOT_COUNT')
    if numeric(r['incumbent_probability'])>1: raise ValueError('INCUMBENT_PROBABILITY_INVALID')
    inc=r['incumbent_receipt']
    if (not isinstance(inc,Mapping) or inc.get('offer_id')!=r['offer_id'] or inc.get('event_id')!=r['event_id'] or str(inc.get('player_id'))!=str(r['player_id']) or inc.get('stat_type')!=stat or inc.get('line')!=line or inc.get('direction')!=direction or inc.get('probability')!=r['incumbent_probability'] or not inc.get('artifact_id') or not inc.get('prediction_id') or utc(inc['recorded_at'])>asof): raise ValueError('INCUMBENT_IDENTITY_OR_CLOCK_INVALID')
    if not fixture_mode and inc.get('independent_receipt_verification')!='PASS': raise ValueError('INCUMBENT_ATTESTATION_REQUIRED')
    return dict(event_id=r['event_id'],player_id=str(r['player_id']),offer_id=r['offer_id'],start=start,asof=asof,settled=settled,x=x,y=y,stat=stat,line=line,direction=direction,incumbent=r['incumbent_probability'],incumbent_receipt=dict(inc),snapshot_sha256=r['snapshot_sha256'],outcome_sha256=r['outcome_sha256'])

def _prob(mu,residuals,stat,line,direction):
    draws=np.maximum(0,np.rint(mu+residuals))
    totals=draws[:,list(STATS[stat])].sum(axis=1)
    return float(np.mean(totals>line if direction=='MORE' else totals<line))

def _scores(prob,y):
    p=np.asarray(prob); y=np.asarray(y); eps=1e-12
    return {'brier':float(np.mean((p-y)**2)),'log_loss':float(np.mean(-(y*np.log(np.clip(p,eps,1))+(1-y)*np.log(np.clip(1-p,eps,1)))))}

def train_and_compare(rows, *, fixture_mode=False, min_events_per_split=20, ridge_alpha=1.0):
    """Three chronological blocks: fit, held-out joint residuals, untouched test.

    No hyperparameter or calibration selection on test. Baseline input must be the
    frozen same-offer incumbent prediction. Fixture mode is intentionally marked.
    """
    if isinstance(min_events_per_split,bool) or not isinstance(min_events_per_split,int) or min_events_per_split<2: raise ValueError('SPLIT_MINIMUM_INVALID')
    if not fixture_mode and min_events_per_split<20: raise ValueError('REAL_COHORT_MINIMUM_INVALID')
    if numeric(ridge_alpha)<=0: raise ValueError('ALPHA_INVALID')
    data=[_row(r,fixture_mode=fixture_mode) for r in rows]; event_times={}; seen=set(); player_events=set()
    if not data: raise ValueError('INSUFFICIENT_CHRONOLOGICAL_COHORT')
    if len({r['stat'] for r in data})!=1: raise ValueError('MIXED_ROUTE_COHORT')
    for r in data:
        e=r['event_id']; t=r['start']; key=(e,r['player_id']); offer=r['offer_id']
        if e in event_times and event_times[e]!=t: raise ValueError('EVENT_CLOCK_CONFLICT')
        event_times[e]=t
        # One statistical thesis per player-event; never count sides/alternate lines twice.
        if key in player_events or offer in seen: raise ValueError('DUPLICATE_THESIS')
        player_events.add(key);seen.add(offer)
    times=sorted(set(event_times.values())); n=len(times); a=int(n*.6);b=int(n*.8)
    if min(a,b-a,n-b)<min_events_per_split: raise ValueError('INSUFFICIENT_CHRONOLOGICAL_COHORT')
    train=[r for r in data if r['start']<times[a]]; resid=[r for r in data if times[a]<=r['start']<times[b]]; test=[r for r in data if r['start']>=times[b]]
    for earlier,later in ((train,resid),(resid,test)):
        if max(r['settled'] for r in earlier)>=min(r['asof'] for r in later): raise ValueError('LABEL_AVAILABILITY_LEAKAGE')
    for part in (train,resid,test): part.sort(key=lambda r:(r['start'],r['event_id'],r['player_id']))
    canonical_rows=[{**r,'start':r['start'].isoformat(),'asof':r['asof'].isoformat(),'settled':r['settled'].isoformat()} for r in sorted(data,key=lambda r:(r['start'],r['event_id'],r['player_id']))]
    dataset_sha256=digest(canonical_rows)
    X=np.asarray([r['x'] for r in train]);Y=np.asarray([r['y'] for r in train]); center=X.mean(axis=0); scale=X.std(axis=0);scale[scale==0]=1
    Z=(X-center)/scale; design=np.column_stack((np.ones(len(Z)),Z)); penalty=np.eye(design.shape[1])*ridge_alpha;penalty[0,0]=0
    beta=np.linalg.solve(design.T@design+penalty,design.T@Y)
    def predict(x): return np.r_[1,(np.asarray(x)-center)/scale]@beta
    residuals=np.asarray([np.asarray(r['y'])-predict(r['x']) for r in resid])
    p=[];baseline=[];labels=[];paired=[]
    for r in sorted(test,key=lambda r:(r['start'],r['event_id'],r['player_id'])):
        prob=_prob(predict(r['x']),residuals,r['stat'],r['line'],r['direction']); total=sum(r['y'][i] for i in STATS[r['stat']]); label=int(total>r['line'] if r['direction']=='MORE' else total<r['line'])
        p.append(prob);baseline.append(r['incumbent']);labels.append(label);paired.append({'event_id':r['event_id'],'player_id':r['player_id'],'offer_id':r['offer_id'],'probability':prob,'incumbent_probability':r['incumbent'],'outcome':label})
    artifact={'version':VERSION,'features':list(FEATURE_NAMES),'center':center.tolist(),'scale':scale.tolist(),'beta':beta.tolist(),'joint_residuals':residuals.tolist(),'ridge_alpha':ridge_alpha,'dataset_sha256':dataset_sha256,'split_boundaries':{'residual_start':times[a].isoformat(),'test_start':times[b].isoformat()},'stat_type':data[0]['stat'],'evidence_class':'SYNTHETIC_FIXTURE' if fixture_mode else 'RESEARCH_ATTESTED_INPUTS','calibrated':False,'can_execute':False,'probability_publishable':False,'rank_eligible':False}
    metrics={'challenger':_scores(p,labels),'incumbent':_scores(baseline,labels),'paired_n':len(test)}
    return {'artifact':artifact,'artifact_sha256':digest(artifact),'metrics':metrics,'dataset_sha256':dataset_sha256,'paired_test':paired,'split_counts':{'train':len(train),'residual':len(resid),'test':len(test)},'status':'FIXTURE_ONLY' if fixture_mode else 'RESEARCH_ONLY_UNCALIBRATED','can_execute':False,'probability_publishable':False,'rank_eligible':False,'certification_status':'NOT_CERTIFIED'}


def score_context(artifact, report, *, line, stat_type, direction, fixture_mode=False):
    """Reloaded artifact simulation for research only; never return a rank."""
    if artifact.get('version')!=VERSION or artifact.get('features')!=list(FEATURE_NAMES) or artifact.get('calibrated') is not False or any(artifact.get(k) is not False for k in ('can_execute','probability_publishable','rank_eligible')): raise ValueError('ARTIFACT_AUTHORITY_OR_SCHEMA_INVALID')
    expected_class="SYNTHETIC_FIXTURE" if fixture_mode else "RESEARCH_ATTESTED_INPUTS"
    if artifact.get("evidence_class") != expected_class: raise ValueError("ARTIFACT_EVIDENCE_CLASS_MISMATCH")
    if stat_type not in STATS or artifact.get('stat_type')!=stat_type or direction not in ('MORE','LESS') or numeric(line)%1!=0.5 or report.get('stat_type')!=stat_type or float(report.get('exact_line'))!=line: raise ValueError('ROUTE_MISMATCH')
    x=np.asarray(vector(report));mu=np.r_[1,(x-np.asarray(artifact['center']))/np.asarray(artifact['scale'])]@np.asarray(artifact['beta']);residual=np.asarray(artifact['joint_residuals'])
    if residual.ndim!=2 or residual.shape[1]!=3 or not len(residual) or not np.isfinite(residual).all() or not np.isfinite(mu).all(): raise ValueError('ARTIFACT_NUMERICAL_INVALID')
    return {'evidence_class':expected_class,'raw_research_probability':_prob(mu,residual,stat_type,line,direction),'component_means':dict(zip(COMPONENTS,mu.tolist())),'calibrated_probability':None,'calibrated_lower_bound':None,'probability_publishable':False,'rank_eligible':False,'can_execute':False}
