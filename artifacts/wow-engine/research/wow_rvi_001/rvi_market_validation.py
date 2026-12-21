"""Offline exact-market distribution diagnostics. Never fits or authorizes production.

Contract identities, distribution bytes and official settlement receipts must still
be authenticated externally. No void probability is inferred from missing labels.
"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import math
import random
from rvi import INERT, stamp


def number(x):
    if isinstance(x, bool) or not isinstance(x, (str, int, float, Decimal)):
        raise ValueError('INVALID_NUMBER')
    try:
        d = Decimal(str(x))
    except InvalidOperation as e:
        raise ValueError('INVALID_NUMBER') from e
    if not d.is_finite():
        raise ValueError('INVALID_NUMBER')
    return d


def distribution(pmf):
    if not isinstance(pmf, dict) or not pmf:
        raise ValueError('DISTRIBUTION_REQUIRED')
    out = {}
    for key, value in pmf.items():
        k, p = number(key), number(value)
        if k in out or not 0 <= p <= 1:
            raise ValueError('INVALID_DISTRIBUTION')
        out[k] = p
    if abs(sum(out.values()) - 1) > Decimal('1e-9'):
        raise ValueError('DISTRIBUTION_NOT_NORMALIZED')
    return out


def exact_line(pmf, line, side):
    """Scalar PMF for total/stat or signed team margin; no half-line interpolation.

    For spreads caller supplies signed target threshold (negative handicap),
    with ABOVE for the selected team's margin. Asian split lines are unsupported.
    """
    threshold = number(line)
    if side not in ('OVER', 'UNDER', 'ABOVE', 'BELOW'):
        raise ValueError('DIRECTION_INVALID')
    if threshold * 2 != (threshold * 2).to_integral_value():
        raise ValueError('UNSUPPORTED_SPLIT_LINE')
    result = dict(WIN=Decimal(0), PUSH=Decimal(0), LOSS=Decimal(0))
    for x, p in distribution(pmf).items():
        label = 'PUSH' if x == threshold else 'WIN' if (x > threshold) == (side in ('OVER','ABOVE')) else 'LOSS'
        result[label] += p
    return {k: float(v) for k,v in result.items()}


def categorical(p, classes):
    if not isinstance(p, dict) or set(p) != set(classes):
        raise ValueError('OUTCOME_SCHEMA_MISMATCH')
    vals = {k: number(v) for k,v in p.items()}
    if any(not 0 <= v <= 1 for v in vals.values()) or abs(sum(vals.values()) - 1) > Decimal('1e-9'):
        raise ValueError('INVALID_CATEGORICAL_PROBABILITIES')
    return {k:float(v) for k,v in vals.items()}


SCHEMAS = {'BINARY': ('WIN','LOSS'), '1X2': ('HOME','DRAW','AWAY'), 'PUSH_AWARE': ('WIN','PUSH','LOSS')}
LANE_FIELDS = ('sport','league','market','period','settlement_rule','side','line','outcome_schema')


def paired_categorical(rows, *, min_events):
    """Final test only. Brier is sum across categories (binary twice scalar Brier).

    Voids, abstentions and incomplete outcomes are separately counted; no implied
    probabilities or fabricated settlement. Each row is an asserted paired contract.
    """
    if type(min_events) is not int or min_events < 1 or not rows:
        raise ValueError('INVALID_COHORT_POLICY')
    lanes = set(); seen = set(); starts = {}; scores = []; counts = defaultdict(int)
    for r in rows:
        lane = tuple(r[k] for k in LANE_FIELDS)
        if not all(isinstance(k,str) and k.strip() for k in lane):
            raise ValueError('LANE_IDENTITY_MISSING')
        lanes.add(lane)
        schema = SCHEMAS.get(r['outcome_schema'])
        if schema is None or r['split'] != 'TEST':
            raise ValueError('UNSUPPORTED_SCHEMA_OR_SPLIT')
        event = (r['sport'], r['league'], r['season'], r['event_id'])
        key = event + (r['contract_id'],)
        if not all(isinstance(k,str) and k.strip() for k in key) or key in seen:
            raise ValueError('CONTRACT_IDENTITY_INVALID')
        seen.add(key)
        issued, start = (stamp(r[k]) for k in ('issued_at','event_start_at'))
        actual = r['actual']
        label = None if actual == 'UNRESOLVED' else stamp(r['label_available_at'])
        if (actual == 'UNRESOLVED' and r.get('label_available_at') is not None) or not issued < start or (label is not None and label < start) or (event in starts and starts[event] != start):
            raise ValueError('CHRONOLOGY_OR_EVENT_CONFLICT')
        starts[event] = start
        if actual not in (*schema, 'VOID', 'UNRESOLVED'):
            raise ValueError('SETTLEMENT_SCHEMA_MISMATCH')
        # Check probabilities even for non-graded rows; absent means abstention.
        base, cand = (categorical(r[k], schema) if r[k] is not None else None for k in ('baseline','challenger'))
        counts['baseline_abstained'] += base is None
        counts['challenger_abstained'] += cand is None
        if actual in ('VOID','UNRESOLVED'):
            counts[actual.lower()] += 1
        elif base is None or cand is None:
            counts['unpaired'] += 1
        else:
            def losses(p):
                return (sum((p[k] - (k == actual))**2 for k in schema), -math.log(max(1e-12,p[actual])))
            scores.append((event, start, losses(base), losses(cand)))
    if len(lanes) != 1:
        raise ValueError('MIXED_EXACT_LANES')
    n = len(scores); events = len({s[0] for s in scores})
    result = {**INERT, 'eligible':len(rows), 'paired':n, 'paired_events':events,
              'coverage':n/len(rows), 'counts':dict(counts), 'lane':next(iter(lanes)),
              'brier_convention':'SUM_OF_CLASS_SQUARED_ERRORS'}
    if events < min_events:
        return {**result,'status':'INSUFFICIENT_PAIRED_EVENTS','baseline':None,'challenger':None}
    def mean(i):
        return dict(brier=sum(s[i][0] for s in scores)/n, log_loss=sum(s[i][1] for s in scores)/n)
    base, cand = mean(2), mean(3)
    return {**result,'status':'DESCRIPTIVE_ONLY','baseline':base,'challenger':cand,
            'delta':{k:cand[k]-base[k] for k in base},'weekly_deltas':weekly_deltas(scores)}


def weekly_deltas(scores):
    """UTC ISO-week blocks; all contracts/events in a week stay together."""
    blocks = defaultdict(lambda: [0,0.,0.])
    for _, start, base, cand in scores:
        year, week, _ = start.isocalendar()
        b = blocks[f'{year}-W{week:02}']; b[0]+=1; b[1]+=cand[0]-base[0]; b[2]+=cand[1]-base[1]
    return dict(sorted(blocks.items()))


def block_interval(blocks, *, replicates, seed, min_blocks):
    if type(replicates) is not int or not 100 <= replicates <= 10000 or type(min_blocks) is not int or min_blocks < 2:
        raise ValueError('INVALID_BOOTSTRAP_POLICY')
    vals = list(blocks.values())
    if any(type(n) is not int or n<1 or not math.isfinite(b) or not math.isfinite(l) for n,b,l in vals):
        raise ValueError('INVALID_BLOCK')
    if len(vals) < min_blocks:
        return {**INERT,'status':'INSUFFICIENT_BLOCKS','blocks':len(vals)}
    rng = random.Random(seed); brier=[]; loss=[]
    for _ in range(replicates):
        sample = rng.choices(vals,k=len(vals)); n=sum(v[0] for v in sample)
        brier.append(sum(v[1] for v in sample)/n); loss.append(sum(v[2] for v in sample)/n)
    def interval(x):
        x.sort(); return [x[int(.025*(len(x)-1))],x[int(.975*(len(x)-1))]]
    return {**INERT,'status':'DESCRIPTIVE_WEEK_BLOCK_ONLY','blocks':len(vals),'replicates':replicates,
            'brier_95':interval(brier),'log_loss_95':interval(loss),'cross_week_team_dependence_modeled':False}


def drift_benchmark(alarms, change_indices, *, length, max_delay):
    """Evaluate predeclared synthetic drift ground truth, not live alarms."""
    if type(length) is not int or length < 1 or type(max_delay) is not int or max_delay < 0:
        raise ValueError('INVALID_DRIFT_POLICY')
    for xs in (alarms, change_indices):
        if any(type(x) is not int or not 0 <= x < length for x in xs) or list(xs) != sorted(set(xs)):
            raise ValueError('INVALID_DRIFT_INDEX')
    unused=set(alarms); delays=[]; misses=0
    for i,c in enumerate(change_indices):
        end=min(c+max_delay,change_indices[i+1]-1 if i+1<len(change_indices) else length-1)
        matches=[a for a in unused if c<=a<=end]
        if matches:
            a=min(matches); unused.remove(a); delays.append(a-c)
        else: misses+=1
    return {**INERT,'status':'DRIFT_BENCHMARK_ONLY','detected':len(delays),'missed':misses,
            'unmatched_alarms':len(unused),'delays':delays,'mean_delay':sum(delays)/len(delays) if delays else None}
