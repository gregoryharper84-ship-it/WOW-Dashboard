"""Offline acceptance adapter. Trusted registries must be supplied by an admitted verifier.
No network, raw input retention, DB writes or production execution.
"""
from copy import deepcopy
from decimal import Decimal, DecimalException
from hashlib import sha256
import json
from validate_capper_minimization import capture, digest, decimal, Rejected, need, opaque, POLICY

REFERENCE_FIELDS = ('source_mapping_version','platform','sport','event_id','player_id','market','period')

def fingerprint(row):
    # The normalized object contains allowlisted structured fields only.
    normalized = dict(row)
    for k in ('line','posted_implied_prob','pricing_drag'):
        if normalized.get(k) is not None:
            v = decimal(normalized[k]); need(abs(v) <= 10**9 and v.as_tuple().exponent >= -12, 'NUMERIC_RANGE')
            normalized[k] = format(v.normalize(), 'f') if v else '0'
    return sha256(json.dumps(normalized,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def key(row):
    return (row['source_id'],row['slip_id'],row['leg_id'],row['revision'])

def accept(rows, *, references, research_scopes, training_scopes, provenance, previous=(), excluded=(), for_training=False):
    """Inputs are trusted reference registries, not claims from the source post.
    previous is the previously admitted append-only structured cohort. excluded
    includes previously conflicted identities. Return new records, reason-only
    quarantine and exclusions. Caller must transactionally persist under lease.
    """
    seen={}; ids={}; new={}; quarantined=[]; conflicts=set(excluded)
    for old in previous:
        k=key(old); f=fingerprint(old)
        need(k not in seen and old['record_id'] not in ids,'INVALID_PREVIOUS_INDEX')
        seen[k]=(f,old['record_id']); ids[old['record_id']]=k
    def reject(row, reason):
        rid=row.get('record_id') if type(row) is dict else None
        try: opaque(rid,'rec')
        except Rejected: rid=None
        quarantined.append({'record_id':rid,'reason_code':reason,'contract_version':POLICY['version']})
    def conflict(k):
        conflicts.add(k)
        if k in new:
            reject(new.pop(k),'IDENTITY_CONFLICT')
    for row in rows:
        try:
            capture(row,for_training=for_training,authorized_research=research_scopes,authorized_training=training_scopes)
            for field in REFERENCE_FIELDS:
                need(row[field] in references.get(field,()),'UNREGISTERED_STRUCTURED_VALUE')
            if row.get('training_scope_digest') is not None: digest(row['training_scope_digest'])
            need(research_scopes[row['research_scope_digest']]==(row['source_id'],row['source_mapping_version']),'RESEARCH_SCOPE_BINDING_MISMATCH')
            if for_training:
                need(training_scopes[row['training_scope_digest']]==(row['source_id'],row['source_mapping_version']),'TRAINING_SCOPE_BINDING_MISMATCH')
            # Independent authority binds source, exact normalized record and cutoff.
            # The receipt digest is excluded from its own payload fingerprint.
            payload={k:v for k,v in row.items() if k!='provenance_digest'}
            f=fingerprint(row)
            need(provenance.get(row['provenance_digest'])==fingerprint(payload),'PROVENANCE_BINDING_MISMATCH')
            k=key(row); rid=row['record_id']
            if k in conflicts: raise Rejected('IDENTITY_CONFLICT')
            if rid in ids and ids[rid]!=k:
                conflict(ids[rid]); conflict(k); raise Rejected('IDENTITY_CONFLICT')
            if k in seen:
                if seen[k]==(f,rid): continue
                conflict(k); raise Rejected('IDENTITY_CONFLICT')
            seen[k]=(f,rid); ids[rid]=k; new[k]=deepcopy(row)
        except Rejected as e: reject(row,str(e))
        except (TypeError,ValueError,KeyError,OverflowError,DecimalException): reject(row,'MALFORMED_STRUCTURED_RECORD')
    return list(new.values()),quarantined,conflicts
