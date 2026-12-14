"""#2918 structural cohort adapter for existing universal paired replay.
Not an authenticator, probability scorer, quote calculator or promotion gate.
One manifest-selected participant per event; market failure does not block a
sporting pair. Exact cutoff and settlement checks precede the existing evaluator.
"""
from collections.abc import Mapping
from datetime import datetime, timezone
from math import isfinite
from v17.underdog_upset_research import EventIdentity


def _utc(x):
    try:
        t = datetime.fromisoformat(x.replace('Z', '+00:00'))
        return t.astimezone(timezone.utc) if t.utcoffset() is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _text(x):
    return isinstance(x, str) and bool(x.strip()) and x == x.strip()


def _event(e):
    return (e.sport, e.event_id)


def _p(p):
    return type(p) in (float, int) and isfinite(p) and 0 < p < 1


def prepare_upset_replay(manifest, rows):
    """Manifest must be predeclared; caller evidence and dates remain unattested.
    Inputs: manifest entries {identity: EventIdentity, selection_id, cutoff,
    event_start, manifest_frozen_at, manifest_receipt_id}; rows keyed by event
    {identity, selection_id, trial, market_role_receipt?}. Trial is the existing
    universal replay triple, additionally carrying settlement_basis on all sides.
    Outright-win adapter convention is exactly line="NO_LINE", direction="WIN";
    this is a research contract, not a production wire-format claim. Never coerce
    supplied line/direction values into this convention.
    Quote role receipt is upstream-reviewed, not verified by this adapter.
    No row gets dropped: one disposition per manifest row and extra input row.
    """
    if not isinstance(manifest, (tuple, list)) or not isinstance(rows, (tuple, list)) or len(manifest)>10000 or len(rows)>10000:
        raise ValueError('UPSET_REPLAY_INPUT_INVALID')
    def valid_identity(e):
        return isinstance(e, EventIdentity) and e.valid()
    index = {}
    for i, row in enumerate(rows):
        e = row.get('identity') if isinstance(row, Mapping) else None
        if valid_identity(e):
            index.setdefault(_event(e), []).append(i)
    roster = {}
    for m in manifest:
        e = m.get('identity') if isinstance(m, Mapping) else None
        if valid_identity(e):
            roster[_event(e)] = roster.get(_event(e), 0)+1
    used = set()
    dispositions, sporting, dogs, favorites = [], [], [], []
    # Fail closed on prediction ID reuse across events, even if the first row
    # otherwise passes. No arbitrary first-wins deduplication.
    receipt_counts = {}
    for row in rows:
        t = row.get('trial') if isinstance(row, Mapping) else None
        if isinstance(t, Mapping):
            for name in ('incumbent','challenger'):
                z=t.get(name)
                rid=z.get('immutable_prediction_id') if isinstance(z, Mapping) else None
                if _text(rid): receipt_counts[rid]=receipt_counts.get(rid,0)+1
    for j,m in enumerate(manifest):
        d={'manifest_index':j,'input_indices':[], 'sporting_status':'HELD', 'market_role':'UNRESOLVED','reason':None,'market_reason':None, 'evaluator_status':None}
        dispositions.append(d)
        e=m.get('identity') if isinstance(m,Mapping) else None
        if not valid_identity(e):
            d['reason']='MANIFEST_IDENTITY_INVALID'; continue
        key=_event(e); inds=index.get(key,[])
        d['event_id']=e.event_id; d['sport']=e.sport
        if roster[key]!=1:
            # Invalid manifest cannot assign an input to multiple manifest rows.
            # Retain all such input rows separately in the extra-input ledger.
            d['reason']='DUPLICATE_MANIFEST_EVENT'; continue
        used.update(inds); d['input_indices']=inds
        if len(inds)>1:
            d['reason']='DUPLICATE_EVENT_OR_SNAPSHOT'; continue
        if not inds:
            d['reason']='MANIFEST_EVENT_MISSING'; continue
        selection=m.get('selection_id'); cutoff=_utc(m.get('cutoff')); start=_utc(m.get('event_start')); frozen=_utc(m.get('manifest_frozen_at'))
        if (selection not in e.participant_ids or not all((cutoff,start,frozen)) or not frozen<=cutoff<start or not _text(m.get('manifest_receipt_id'))):
            d['reason']='MANIFEST_SELECTION_OR_CHRONOLOGY_INVALID'; continue
        row=rows[inds[0]]; trial=row.get('trial')
        if row.get('identity')!=e or row.get('selection_id')!=selection or not isinstance(trial,Mapping):
            d['reason']='EXACT_EVENT_OR_SELECTION_MISMATCH'; continue
        records=[trial.get(k) for k in ('incumbent','challenger','settlement')]
        if any(not isinstance(z,Mapping) for z in records):
            d['reason']='PAIR_TRIPLE_MISSING'; continue
        if any((z.get('sport'),z.get('event_id'),z.get('market'),z.get('period'),z.get('selection'),z.get('settlement_basis'))!=(e.sport,e.event_id,e.market,e.period,selection,e.settlement) or _utc(z.get('event_start_utc'))!=start for z in records):
            d['reason']='PAIR_IDENTITY_OR_SETTLEMENT_MISMATCH'; continue
        # Agreement alone does not establish that the proposition is a win.
        if any(z.get('line') != 'NO_LINE' or z.get('direction') != 'WIN' for z in records):
            d['reason']='PAIR_OUTRIGHT_WIN_CONTRACT_MISMATCH'; continue
        if any(_utc(z.get('forecast_asof_utc'))!=cutoff for z in records[:2]):
            d['reason']='PAIR_FORECAST_CUTOFF_MISMATCH'; continue
        if any(not _text(z.get('immutable_prediction_id')) or receipt_counts.get(z['immutable_prediction_id'])!=1 for z in records[:2]):
            d['reason']='PAIR_RECEIPT_MISSING_OR_REUSED'; continue
        d['sporting_status']='FORWARD_TO_EXISTING_EVALUATOR_UNATTESTED'; sporting.append(trial)
        # Do not infer underdog from p, favorite labels in the forecast, or a
        # draw. Upstream quote admission is a distinct caller claim.
        q=row.get('market_role_receipt')
        if not isinstance(q,Mapping):
            d['market_reason']='MARKET_ROLE_RECEIPT_MISSING'; continue
        fav=q.get('favorite_id'); qt=_utc(q.get('captured_at')); qa=_utc(q.get('available_at'))
        if (q.get('identity')!=e or q.get('selection_id')!=selection or q.get('quote_gate_pass') is not True or not _text(q.get('receipt_id')) or fav not in e.participant_ids or not all((qt,qa)) or not qt<=qa<=cutoff or (cutoff-qt).total_seconds()>900):
            d['market_reason']='MARKET_ROLE_RECEIPT_UNVERIFIED'; continue
        role='FAVORITE' if selection==fav else 'UNDERDOG'
        if q.get('role')!=role or not _p(q.get('no_vig_selection_probability')):
            d['market_reason']='MARKET_ROLE_CONFLICT'; continue
        d['market_role']=role; d['market_reason']='CALLER_DECLARED_QUOTE_GATE_ONLY'
        (dogs if role=='UNDERDOG' else favorites).append(trial)
    extras=[{'input_index':i,'status':'UNMANIFESTED_OR_INVALID_INPUT'} for i in range(len(rows)) if i not in used]
    return {'manifest_received':len(manifest),'input_received':len(rows),'input_indices_reconciled':len(used)+len(extras),'manifest_dispositions':dispositions,'extra_inputs':extras,'sporting_trials':sporting,'underdog_trials':dogs,'favorite_trials':favorites,'input_provenance_attested':False,'promotion_authorized':False,'can_execute':False}


def evaluate_upset_replay(manifest, rows, *, evaluator=None, minimum_n=30):
    """Use existing paired evaluator; no new scoring implementation."""
    if evaluator is None:
        from v17.universal_intelligence_paired_replay import compare_paired_shadow_forecasts
        evaluator=compare_paired_shadow_forecasts
    prepared=prepare_upset_replay(manifest,rows)
    # Carry the native per-row disposition back to the manifest. The cohort
    # metrics are not independent predictions; they are views of the same pairs.
    # Refuse inconsistent evaluator responses rather than treating forwarded
    # rows as accepted. The native evaluator is still the scoring authority.
    forwarded = [d for d in prepared['manifest_dispositions']
                 if d['sporting_status'] == 'FORWARD_TO_EXISTING_EVALUATOR_UNATTESTED']
    results = {}
    for name in ('sporting','underdog','favorite'):
        cohort = (forwarded if name == 'sporting' else
                  [d for d in forwarded if d['market_role'] == name.upper()])
        metrics = evaluator(prepared.pop(name+'_trials'),minimum_n=minimum_n)
        if not isinstance(metrics, Mapping) or not isinstance(metrics.get('rows'), list):
            raise ValueError('UPSET_REPLAY_NATIVE_RESPONSE_INVALID')
        native_rows = metrics['rows']
        if (metrics.get('received') != len(cohort) or len(native_rows) != len(cohort)
                or any(not isinstance(z, Mapping) or type(z.get('row_index')) is not int
                       or z['row_index'] != i or not _text(z.get('status'))
                       or z.get('input_provenance_attested') is not False
                       or z.get('model_probability_publishable') is not False
                       or z.get('can_execute') is not False
                       for i,z in enumerate(native_rows))):
            raise ValueError('UPSET_REPLAY_NATIVE_RESPONSE_INVALID')
        accepted = sum(z['status'] == 'REPLAY_CANDIDATE_UNVERIFIED' for z in native_rows)
        if (metrics.get('eligible_unattested') != accepted
                or metrics.get('held') != len(cohort)-accepted
                or metrics.get('input_provenance_attested') is not False
                or metrics.get('probability_publishable') is not False
                or metrics.get('can_execute') is not False):
            raise ValueError('UPSET_REPLAY_NATIVE_RESPONSE_INVALID')
        for d,z in zip(cohort,native_rows):
            status = z['status']
            if name == 'sporting':
                d['evaluator_status'] = status
                d['sporting_status'] = ('SCORED_UNATTESTED_RESEARCH' if
                    status == 'REPLAY_CANDIDATE_UNVERIFIED' else 'HELD_BY_EXISTING_EVALUATOR')
                if d['sporting_status'] == 'HELD_BY_EXISTING_EVALUATOR':
                    d['reason'] = status
            elif d['evaluator_status'] != status:
                raise ValueError('UPSET_REPLAY_COHORT_DISPOSITION_CONFLICT')
        results[name] = metrics
    prepared.update({name+'_metrics':m for name,m in results.items()})
    return prepared
