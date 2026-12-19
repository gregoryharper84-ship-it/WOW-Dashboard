"""Offline research-only calibration challengers; never imports a production scorer."""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path
from collections import defaultdict
from datetime import timedelta
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.isotonic import IsotonicRegression
from rvi import INERT, audit, digest, metrics, stamp
from rvi_preservation import preservation_report

EVENT_KEYS = ('sport', 'league', 'season', 'event_id')
LANE_KEYS = ('sport', 'league', 'market', 'period', 'side')

def event_key(row):
    return tuple(row[k] for k in EVENT_KEYS)

def lane_key(row):
    k = tuple(row[x] for x in LANE_KEYS)
    if not all(isinstance(x, str) and x.strip() for x in k):
        raise ValueError('MISSING_LANE_IDENTITY')
    return k

def checked_bytes(root, entry):
    """Read and hash an explicitly listed, root-contained immutable file."""
    path = Path(entry['path'])
    if path.is_absolute() or '..' in path.parts:
        raise ValueError('UNSAFE_PATH')
    path = (root / path).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('UNSAFE_PATH')
    raw = path.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if actual != entry['sha256']:
        raise ValueError('DIGEST_MISMATCH')
    return raw, actual, path

def load_manifest(path):
    """Bind input bytes, not their external authenticity or capture time."""
    path = Path(path).resolve(strict=True)
    root = path.parent
    manifest_bytes = path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest['schema'] != 'WOW_RVI_OFFLINE_V2':
        raise ValueError('MANIFEST_SCHEMA')
    required = ('rows', 'baseline_artifact', 'candidate_artifact', 'baseline_calibrator', 'candidate_calibrator')
    files = {name: checked_bytes(root, manifest[name]) for name in required}
    source_files = [checked_bytes(root, x) for x in manifest['sources']]
    if not source_files:
        raise ValueError('NO_SOURCES')
    paths = [x[2] for x in files.values()] + [x[2] for x in source_files]
    if len(set(paths)) != len(paths) or path in paths:
        raise ValueError('DUPLICATE_FILE')
    if files['baseline_artifact'][1] == files['candidate_artifact'][1]:
        raise ValueError('IDENTICAL_ARTIFACTS')
    rows = json.loads(files['rows'][0])
    if not isinstance(rows, list) or not rows:
        raise ValueError('NO_ROWS')
    source_hashes = {x[1] for x in source_files}
    bindings = {k: files[k][1] for k in required if k != 'rows'}
    for row in rows:
        lane_key(row)
        for k, h in bindings.items():
            if row.get(k + '_sha256') != h:
                raise ValueError('ROW_ARTIFACT_BINDING_MISMATCH')
        for feature in row['features'].values():
            if feature['sha256'] not in source_hashes:
                raise ValueError('UNBOUND_FEATURE_BYTES')
    return rows, {**INERT, 'manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
                  'inputs': {k: x[1] for k, x in files.items()},
                  'source_sha256': sorted(source_hashes), 'byte_binding_verified': True,
                  'source_attestation_verified': False, 'status': 'LOCAL_BYTES_ONLY'}

def features(p, method):
    p = np.clip(np.asarray(p, dtype=float), 1e-8, 1 - 1e-8)
    if method == 'beta':
        return np.column_stack((np.log(p), -np.log1p(-p)))
    return (np.log(p)-np.log1p(-p)).reshape(-1,1)

def fit_calibrator(rows, method, *, min_events):
    if any(r['split'] != 'CAL' for r in rows):
        raise ValueError('CAL_ONLY')
    if len({event_key(r) for r in rows}) < min_events or len({r['actual'] for r in rows}) != 2:
        raise ValueError('INSUFFICIENT_CALIBRATION')
    p = [r['challenger'] for r in rows]; y = [r['actual'] for r in rows]
    if method == 'isotonic':
        if len(set(p)) < 2: raise ValueError('CONSTANT_PROBABILITIES')
        model = IsotonicRegression(out_of_bounds='clip').fit(p,y)
        return lambda x: model.predict(x), {'x':model.X_thresholds_.tolist(), 'y':model.y_thresholds_.tolist()}
    if method not in ('platt','beta'):
        raise ValueError('UNKNOWN_CALIBRATOR')
    # Fixed hyperparameter; no holdout tuning.
    model = LogisticRegression(C=1.0, solver='lbfgs', max_iter=1000).fit(features(p,method),y)
    return lambda x: model.predict_proba(features(x,method))[:,1], {'coef':model.coef_.tolist(),'intercept':model.intercept_.tolist(),'C':1.0}

def clustered_delta(rows, *, replicates, seed):
    """Paired event-cluster bootstrap, descriptive (not season-block inference)."""
    if type(replicates) is not int or not 100 <= replicates <= 10000:
        raise ValueError('BOOTSTRAP_REPLICATES')
    groups = defaultdict(list)
    for r in rows:
        groups[event_key(r)].append((r['candidate_score']-r['actual'])**2-(r['baseline']-r['actual'])**2)
    if len(groups) < 2:
        raise ValueError('INSUFFICIENT_EVENT_CLUSTERS')
    keys = sorted(groups); sums = np.array([sum(groups[k]) for k in keys]); ns = np.array([len(groups[k]) for k in keys])
    rng = np.random.default_rng(seed); samples = []
    for _ in range(replicates):
        ix = rng.integers(0,len(keys),len(keys)); samples.append(float(sums[ix].sum()/ns[ix].sum()))
    return {'clusters':len(keys),'replicates':replicates,'seed':seed,'percentile_95':np.quantile(samples,[.025,.975]).tolist(),
            'scope':'EVENT_CLUSTER_DESCRIPTIVE_NOT_INDEPENDENT_SEASON_PROOF'}

def compare_calibrators(rows, *, min_events, gap_hours=0, shrinkage=100, replicates=1000, seed=3082):
    """Fit on CAL only, evaluate on TEST only, never choose winner on TEST.

    Hierarchical challenger is explicit within-lane partial pooling of subgroup
    Platt estimates toward lane Platt, not a Bayesian multilevel posterior.
    All rows in each call must be one exact sport/league/market/period/side.
    """
    gate = audit(rows,min_events=min_events,gap_hours=gap_hours)
    if gate['errors']: return gate
    if not math.isfinite(shrinkage) or shrinkage <= 0: raise ValueError('INVALID_SHRINKAGE')
    if len({lane_key(r) for r in rows}) != 1: raise ValueError('MIXED_LANES')
    for r in rows:
        if not isinstance(r.get('subgroup'), str) or not r['subgroup'].strip(): raise ValueError('SUBGROUP_REQUIRED')
    cal = [r for r in rows if r['split']=='CAL']; test = [r for r in rows if r['split']=='TEST']
    p = [r['challenger'] for r in test]
    base = metrics(test,'baseline')
    results = {}; fitted = {}
    def report(name, values, params):
        scored = [{**r,'candidate_score':float(v)} for r,v in zip(test,values)]
        m = metrics(scored,'candidate_score')
        results[name] = {'metrics':m,'delta_brier':m['brier']-base['brier'],'delta_log_loss':m['log_loss']-base['log_loss'],
                         'clustered_delta_brier':clustered_delta(scored,replicates=replicates,seed=seed),'fit_sha256':digest(params),
                         'preservation':preservation_report(scored,candidate_bound_key='challenger_lower_bound' if name=='raw_candidate' else None)}
    report('raw_candidate',p,{'method':'identity'})
    for method in ('platt','beta','isotonic'):
        try:
            fn, params = fit_calibrator(cal,method,min_events=min_events)
        except ValueError as e:
            results[method]={'status':'HELD','reason':str(e)}; continue
        fitted[method]=(fn,params); report(method,fn(p),params)
    if 'platt' in fitted:
        global_fn, global_params = fitted['platt']; values=global_fn(p).copy(); parameters={'lane':global_params,'shrinkage':shrinkage,'subgroups':{}}
        for name in sorted({r['subgroup'] for r in cal}):
            group=[r for r in cal if r['subgroup']==name]
            n=len({event_key(r) for r in group})
            try: fn, params=fit_calibrator(group,'platt',min_events=min_events)
            except ValueError: continue
            w=n/(n+shrinkage); ix=[i for i,r in enumerate(test) if r['subgroup']==name]
            if ix: values[ix]=(1-w)*values[ix]+w*fn([p[i] for i in ix])
            parameters['subgroups'][name]={'n':n,'weight':w,'parameters':params}
        report('partial_pool_platt',values,parameters)
    else: results['partial_pool_platt']={'status':'HELD','reason':'LANE_CALIBRATION_UNAVAILABLE'}
    return {**gate,'status':'OFFLINE_COMPARISON_ONLY','input_sha256':digest(rows),'lane':lane_key(test[0]),'baseline':base,'methods':results,
            'cal_events':len({event_key(r) for r in cal}),'test_events':len({event_key(r) for r in test}),
            'selection_authorized':False,'source_attestation_verified':False}

def walk_forward_windows(rows, *, boundaries, gap_hours=0):
    """Predeclared time boundaries, expanding TRAIN, disjoint CAL/TEST within folds.

    Use event starts to assign all related contracts together; remove rows whose
    issuance or settlement would violate the next window cutoff. Each final test
    window is disjoint. No training occurs in this function.
    """
    if not math.isfinite(gap_hours) or gap_hours<0: raise ValueError('INVALID_GAP')
    gap=timedelta(hours=gap_hours); last=None; result=[]; starts={}; keys=set()
    for r in rows:
        k=event_key(r); t=stamp(r['event_start_at']); identity=k+(r['contract_id'],)
        if identity in keys or (k in starts and starts[k]!=t): raise ValueError('EVENT_IDENTITY_CONFLICT')
        keys.add(identity); starts[k]=t
    for a,b,c in boundaries:
        a,b,c=map(stamp,(a,b,c))
        if not a<b<c or (last is not None and b<last): raise ValueError('OVERLAPPING_TEST_WINDOWS')
        last=c; groups=defaultdict(list)
        for r in rows: groups[event_key(r)].append(r)
        fold=[]; excluded=0
        for k,group in groups.items():
            t=starts[k]
            if t>=c: continue
            split='TRAIN' if t<a else 'CAL' if t<b else 'TEST'
            if split!='TRAIN' and any(stamp(r['issued_at']) < (a if split=='CAL' else b) for r in group): excluded+=len(group); continue
            cutoff=a if split=='TRAIN' else b if split=='CAL' else None
            if cutoff and any(stamp(r['label_available_at'])+gap>=cutoff for r in group): excluded+=len(group); continue
            fold.extend({**r,'split':split} for r in group)
        result.append({'boundaries':[x.isoformat() for x in (a,b,c)],'rows':fold,'excluded_rows':excluded})
    return result

def adaptive_platt(rows, *, min_events, gap_hours=0, window_events=200):
    """Prequential challenger: only labels settled strictly before each issuance.

    Uses frozen pre-existing base scores; not a static final-holdout experiment.
    Does not tune the window against the test set or replace a production weight.
    """
    gate=audit(rows,min_events=min_events,gap_hours=gap_hours)
    if gate['errors']: return gate
    if type(window_events) is not int or window_events < min_events: raise ValueError('INVALID_WINDOW')
    if len({lane_key(r) for r in rows}) != 1: raise ValueError('MIXED_LANES')
    gap=timedelta(hours=gap_hours); cal=[r for r in rows if r['split']=='CAL']; test=[r for r in rows if r['split']=='TEST']; scored=[]; receipts=[]
    groups=defaultdict(list)
    for r in cal+test: groups[event_key(r)].append(r)
    for r in sorted(test,key=lambda x:(stamp(x['issued_at']),event_key(x),x['contract_id'])):
        cutoff=stamp(r['issued_at']); eligible=[]
        for k, group in groups.items():
            if k!=event_key(r) and max(stamp(x['label_available_at']) for x in group)+gap<cutoff:
                eligible.append((max(stamp(x['label_available_at']) for x in group),k,group))
        eligible=sorted(eligible,key=lambda x:(x[0],x[1]))[-window_events:]
        fit=[{**x,'split':'CAL'} for _,_,g in eligible for x in g]
        try: fn, params=fit_calibrator(fit,'platt',min_events=min_events)
        except ValueError: continue
        scored.append({**r,'adaptive':float(fn([r['challenger']])[0])})
        receipts.append({'event':event_key(r),'contract':r['contract_id'],'issued_at':r['issued_at'],
                         'fit_events':len(eligible),'latest_label_available_at':eligible[-1][0].isoformat(),'fit_sha256':digest(params)})
    return {**gate,'status':'PREQUENTIAL_DIAGNOSTIC_ONLY','test_rows':len(test),'scored':len(scored),'coverage':len(scored)/len(test),
            'baseline_matched':metrics(scored,'baseline') if scored else None,'adaptive_matched':metrics(scored,'adaptive') if scored else None,'fit_receipts':receipts}


def ewma(values, *, target, alpha, threshold):
    if not all(math.isfinite(x) for x in (target,alpha,threshold)) or not 0<alpha<=1 or threshold<=0: raise ValueError('INVALID_EWMA_POLICY')
    level=target; alarms=[]
    for i,x in enumerate(values):
        if not math.isfinite(x): raise ValueError('INVALID_DRIFT_INPUT')
        level=alpha*x+(1-alpha)*level
        if abs(level-target)>=threshold: alarms.append(i); level=target
    return {**INERT,'status':'DIAGNOSTIC_ONLY','alarm_indices':alarms}


def mask_plan(rows, *, features_to_mask, fraction, seed, contiguous=False):
    """Generate deterministic event-level removal instructions, never impute/score."""
    if not 0<=fraction<=1 or not features_to_mask or any(not isinstance(x,str) or not x.strip() for x in features_to_mask): raise ValueError('INVALID_MASK_POLICY')
    if any(r['split']!='TEST' for r in rows): raise ValueError('TEST_ONLY_MASK')
    starts={}
    for r in rows:
        k=event_key(r); t=stamp(r['event_start_at'])
        if k in starts and starts[k]!=t: raise ValueError('EVENT_START_CONFLICT')
        starts[k]=t
    keys=sorted(starts,key=lambda k:(starts[k],k)); rng=np.random.default_rng(seed); n=math.floor(len(keys)*fraction)
    if contiguous:
        first=int(rng.integers(0,len(keys)-n+1)); selected=keys[first:first+n]
    else: selected=[keys[i] for i in sorted(rng.choice(len(keys),n,replace=False))]
    return {**INERT,'status':'MASK_INSTRUCTIONS_ONLY','selected_events':selected,'features':sorted(set(features_to_mask)),
            'seed':seed,'fraction':fraction,'contiguous':contiguous}
