"""Offline binary-event research preflight. No network, registry or production writes."""
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from collections import defaultdict

INERT = dict(can_execute=False, probability_publishable=False, promotion_authorized=False,
             model_certified=False, evidence_only=True, source_attestation_verified=False)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def stamp(value):
    t = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if t.utcoffset() is None:
        raise ValueError('NAIVE_TIMESTAMP')
    return t.astimezone(timezone.utc)


def audit(rows, *, min_events, gap_hours=0):
    """Require exact contracts, feature availability, pregame scoring and disjoint folds.

    Input timestamps and hashes are assertions, not independent attestation.
    Same event may contain multiple contracts, but never cross partitions.
    """
    if type(min_events) is not int or min_events < 1 or not math.isfinite(gap_hours) or gap_hours < 0:
        raise ValueError('INVALID_PREDECLARED_POLICY')
    folds = defaultdict(list)
    identities, events = set(), {}
    errors = []
    for r in rows:
        try:
            event = tuple(r[k] for k in ('sport','league','season','event_id'))
            key = event + (r['contract_id'],)
            if not all(isinstance(k,str) and k.strip() for k in key):
                raise ValueError('IDENTITY_MISSING')
            split = r['split']
            if split not in ('TRAIN','CAL','TEST'):
                raise ValueError('SPLIT_INVALID')
            if key in identities or (event in events and events[event] != split):
                raise ValueError('DUPLICATE_OR_CROSS_SPLIT_EVENT')
            issued, start, label = (stamp(r[k]) for k in ('issued_at','event_start_at','label_available_at'))
            if not issued < start <= label:
                raise ValueError('PREGAME_OR_LABEL_INVALID')
            features = r['features']
            if not isinstance(features,dict) or not features:
                raise ValueError('FEATURE_LINEAGE_MISSING')
            for name, f in features.items():
                if f['role'] != 'FEATURE' or not stamp(f['observed_at']) <= stamp(f['available_at']) <= issued:
                    raise ValueError('FEATURE_NOT_ASOF')
                h = f['sha256']
                if not isinstance(h,str) or len(h)!=64 or any(c not in '0123456789abcdef' for c in h):
                    raise ValueError('FEATURE_DIGEST_INVALID')
            for name in ('baseline','challenger'):
                p=r[name]
                if isinstance(p,bool) or not isinstance(p,(float,int)) or not math.isfinite(p) or not 0<=p<=1:
                    raise ValueError('INVALID_PROBABILITY')
            if type(r['actual']) is not int or r['actual'] not in (0,1):
                raise ValueError('INVALID_BINARY_LABEL')
            identities.add(key); events[event]=split
            folds[split].append((event,issued,start,label,r))
        except (KeyError,TypeError,ValueError,AttributeError,OverflowError) as e:
            errors.append(str(e))
    for s in ('TRAIN','CAL','TEST'):
        if len({x[0] for x in folds[s]})<min_events:
            errors.append('INSUFFICIENT_'+s)
    for a,b in [('TRAIN','CAL'),('CAL','TEST')]:
        if folds[a] and folds[b] and max(x[3] for x in folds[a])+timedelta(hours=gap_hours)>=min(x[1] for x in folds[b]):
            errors.append('LABEL_OR_EMBARGO_OVERLAP_'+a+'_'+b)
    return {**INERT,'status':'HELD' if errors else 'STRUCTURAL_PREFLIGHT_ONLY','errors':errors,
            'events_by_split':{s:len({x[0] for x in folds[s]}) for s in ('TRAIN','CAL','TEST')}}


def metrics(rows, field):
    if not rows: raise ValueError('EMPTY_COHORT')
    n=len(rows); p=[r[field] for r in rows]; y=[r['actual'] for r in rows]
    bins=[]
    for i in range(10):
        b=[(a,v) for a,v in zip(p,y) if min(int(a*10),9)==i]
        if b: bins.append({'bin':i,'n':len(b),'p':sum(a for a,v in b)/len(b),'y':sum(v for a,v in b)/len(b)})
    return {'n':n,'brier':sum((a-v)**2 for a,v in zip(p,y))/n,
            'log_loss':-sum(v*math.log(max(1e-12,a))+(1-v)*math.log(max(1e-12,1-a)) for a,v in zip(p,y))/n,
            'ece':sum(b['n']*abs(b['p']-b['y']) for b in bins)/n,'bins':bins}


def paired_report(rows, *, min_events, gap_hours=0):
    out=audit(rows,min_events=min_events,gap_hours=gap_hours)
    if out['errors']: return out
    test=[r for r in rows if r['split']=='TEST']
    base=metrics(test,'baseline'); cand=metrics(test,'challenger')
    return {**out,'input_sha256':digest(rows),'baseline':base,'challenger':cand,
            'delta_brier':cand['brier']-base['brier'],'delta_log_loss':cand['log_loss']-base['log_loss'],
            'interpretation':'DESCRIPTIVE_ONLY_NO_CERTIFICATION'}


def cusum(values, *, target, allowance, threshold):
    """Two-sided diagnostic; threshold must be frozen before test. No actions."""
    if not all(math.isfinite(x) for x in (target,allowance,threshold)) or allowance<0 or threshold<=0:
        raise ValueError('INVALID_DRIFT_POLICY')
    upper=lower=0.; alarms=[]
    for i,x in enumerate(values):
        if not math.isfinite(x): raise ValueError('INVALID_DRIFT_INPUT')
        upper=max(0.,upper+x-target-allowance); lower=max(0.,lower+target-x-allowance)
        if max(upper,lower)>=threshold:
            alarms.append(i); upper=lower=0.
    return {**INERT,'alarm_indices':alarms,'status':'DIAGNOSTIC_ONLY'}


def missingness_report(rows, scenario, scores):
    """Compare an independently scored masked scenario with its complete-data cohort.

    scores: mapping from exact contract tuple to a probability or None (abstention).
    Does not generate masked predictions or verify the masking procedure.
    """
    if not isinstance(scenario,str) or not scenario.strip() or not rows:
        raise ValueError('INVALID_SCENARIO')
    def key(r): return tuple(r[k] for k in ('sport','league','season','event_id','contract_id'))
    identities={key(r) for r in rows}
    if len(identities)!=len(rows) or set(scores)!=identities:
        raise ValueError('SCENARIO_COHORT_MISMATCH')
    matched=[]
    for r in rows:
        p=scores[key(r)]
        if p is None: continue
        if isinstance(p,bool) or not isinstance(p,(float,int)) or not math.isfinite(p) or not 0<=p<=1:
            raise ValueError('INVALID_SCENARIO_SCORE')
        if type(r['actual']) is not int or r['actual'] not in (0,1):
            raise ValueError('INVALID_BINARY_LABEL')
        q=r['challenger']
        if isinstance(q,bool) or not isinstance(q,(float,int)) or not math.isfinite(q) or not 0<=q<=1:
            raise ValueError('INVALID_COMPLETE_SCORE')
        matched.append({**r,'masked':p})
    complete=metrics(matched,'challenger') if matched else None
    masked=metrics(matched,'masked') if matched else None
    return {**INERT,'status':'SCENARIO_DIAGNOSTIC_ONLY','scenario':scenario,'eligible':len(rows),
            'scored':len(matched),'abstained':len(rows)-len(matched),'coverage':len(matched)/len(rows),
            'complete_matched':complete,'masked_matched':masked,
            'delta_brier':masked['brier']-complete['brier'] if masked else None}
