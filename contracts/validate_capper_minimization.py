"""Offline research-only validator. No network, DB, or execution authority."""
from datetime import datetime, date, timezone
from decimal import Decimal, InvalidOperation
import re
from pathlib import Path
import yaml

POLICY = yaml.safe_load(Path(__file__).with_name('wow_v2_capper_minimization.yaml').read_text())
DIGEST = re.compile(r'[0-9a-f]{64}\Z')
OPAQUE = re.compile(r'(?:rec|src|slip|leg)_[a-f0-9]{16,64}\Z')
TOKEN = re.compile(r'[A-Za-z0-9_.:-]{1,96}\Z')
TAGS = {'BLOWOUT_MINUTES','USAGE_TRAP','PACE_MISMATCH','JUICE_INEFFICIENCY','ROTATION_MISMATCH','OPPORTUNITY_SHORTFALL','CONVERSION_VARIANCE','INJURY_EXIT','CORRELATION_CONFLICT','PERIOD_MISMATCH','RECAP_OMISSION','UNKNOWN_CAUSE'}
MAX_FRACTIONAL_DIGITS = 12
class Rejected(ValueError):
    pass

def need(condition, reason):
    if not condition:
        raise Rejected(reason)

def shape(kind, row):
    need(type(row) is dict, 'INVALID_RECORD')
    s = POLICY['row_schema'][kind]
    keys = set(row)
    need(keys <= set(s['required'] + s['optional']), 'FIELD_NOT_ALLOWLISTED')
    need(set(s['required']) <= keys, 'MISSING_REQUIRED_FIELD')

def decimal(v):
    need(type(v) in (str, int, float, Decimal), 'INVALID_NUMERIC_FIELD')
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        raise Rejected('INVALID_NUMERIC_FIELD') from None
    need(d.is_finite(), 'INVALID_NUMERIC_FIELD')
    return d

def bounded_decimal(v, *, reason='INVALID_NUMERIC_FIELD'):
    d = decimal(v)
    need(abs(d) <= 10**9 and d.as_tuple().exponent >= -MAX_FRACTIONAL_DIGITS, reason)
    return d

def utc(v):
    need(type(v) is str, 'INVALID_TIMESTAMP')
    try:
        d = datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError:
        raise Rejected('INVALID_TIMESTAMP') from None
    need(d.tzinfo is not None and d.utcoffset() == timezone.utc.utcoffset(d), 'UTC_REQUIRED')
    return d

def opaque(v, prefix):
    need(type(v) is str and v.startswith(prefix+'_') and OPAQUE.fullmatch(v), 'INVALID_OPAQUE_ID')

def digest(v):
    need(type(v) is str and DIGEST.fullmatch(v), 'INVALID_EVIDENCE_DIGEST')

def token(v):
    need(type(v) is str and TOKEN.fullmatch(v), 'INVALID_STRUCTURED_FIELD')

def capture(row, *, for_training=False, authorized_research=(), authorized_training=()):
    shape('capture', row)
    for field, prefix in [('record_id','rec'),('source_id','src'),('slip_id','slip'),('leg_id','leg')]: opaque(row[field], prefix)
    for field in ['source_mapping_version','platform','sport','event_id','player_id','market','period']: token(row[field])
    need(type(row['revision']) is int and row['revision'] >= 0, 'INVALID_REVISION')
    need(type(row['is_live_play']) is bool, 'INVALID_LIVE_FLAG')
    try: date.fromisoformat(row['game_date'])
    except (ValueError, TypeError): raise Rejected('INVALID_GAME_DATE') from None
    post, captured, start = (utc(row[k]) for k in ('posted_at','captured_at','event_start_at'))
    need(post <= captured, 'CAPTURE_PRECEDES_POST')
    if not row['is_live_play']: need(post < start and captured < start, 'PREGAME_LOCK_UNVERIFIED')
    need(row['direction'] in ('OVER','UNDER') and row['comparator'] in ('GT','GE','LT','LE'), 'INVALID_COMPARATOR')
    need((row['direction']=='OVER') == (row['comparator'] in ('GT','GE')), 'DIRECTION_COMPARATOR_MISMATCH')
    bounded_decimal(row['line'])
    for key in ('provenance_digest','research_scope_digest'): digest(row[key])
    need(row['research_scope_digest'] in authorized_research, 'RESEARCH_SCOPE_UNVERIFIED')
    if row.get('posted_implied_prob') is not None:
        need(0 < bounded_decimal(row['posted_implied_prob'], reason='INVALID_PROBABILITY') < 1, 'INVALID_PROBABILITY')
    if row.get('pricing_drag') is not None:
        need(-1 <= bounded_decimal(row['pricing_drag'], reason='INVALID_PRICING_GAP') <= 1, 'INVALID_PRICING_GAP')
    # Shape-validate optional training digests even in research-only mode so
    # raw payload text cannot ride through as an unchecked optional field.
    if row.get('training_scope_digest') is not None:
        digest(row['training_scope_digest'])
    if for_training:
        need(not row['is_live_play'], 'LIVE_TRAINING_EXCLUDED')
        need(row.get('posted_implied_prob') is not None, 'MISSING_PRICED_TRAINING_INPUT')
        digest(row.get('training_scope_digest'))
        need(row['training_scope_digest'] in authorized_training, 'TRAINING_SCOPE_UNVERIFIED')
    return True

def sporting_grade(row, original, *, verified_final_digests=None):
    shape('sporting_grade', row)
    for k in ('record_id','event_id','player_id','market','period'): need(row[k] == original[k], 'EXACT_IDENTITY_MISMATCH')
    need(row['final'] is True, 'NOT_FINAL')
    digest(row['official_evidence_digest'])
    # Trusted registry must bind digest -> exact identity + official value.
    # Membership alone must not authorize a fabricated actual_value/grade.
    registry = {} if verified_final_digests is None else verified_final_digests
    need(type(registry) is dict, 'OFFICIAL_EVIDENCE_UNVERIFIED')
    binding = registry.get(row['official_evidence_digest'])
    need(type(binding) is dict, 'OFFICIAL_EVIDENCE_UNVERIFIED')
    for k in ('event_id','player_id','market','period'):
        need(binding.get(k) == row[k], 'OFFICIAL_RESULT_IDENTITY_MISMATCH')
    need(utc(row['graded_at']) >= utc(original['event_start_at']), 'GRADE_PRECEDES_EVENT')
    actual, line = bounded_decimal(row['actual_value']), decimal(original['line'])
    need(decimal(binding['actual_value']) == actual, 'OFFICIAL_RESULT_VALUE_MISMATCH')
    margin = actual-line if original['direction']=='OVER' else line-actual
    need(decimal(row['margin_to_line']) == margin, 'MARGIN_MISMATCH')
    # A sporting comparator result is not a platform financial settlement.
    expected = 'MET' if (margin > 0 or (margin == 0 and original['comparator'] in ('GE','LE'))) else ('EQUAL' if margin == 0 else 'MISSED')
    need(row['grade'] == expected, 'SPORTING_GRADE_MISMATCH')
    if row.get('minutes_played') is not None: need(bounded_decimal(row['minutes_played']) >= 0, 'INVALID_MINUTES')
    tags = row.get('failure_tags', [])
    need(type(tags) is list and all(type(t) is str and t in TAGS for t in tags), 'INVALID_FAILURE_TAG')
    return True

def manifest(row, *, authorized_training=()):
    shape('artifact_manifest', row)
    need(row['contract_id'] == POLICY['contract_id'] and row['contract_version'] == POLICY['version'], 'CONTRACT_MISMATCH')
    for key in ('can_execute','probability_publishable','promotion_authorized'): need(row[key] is False, 'AUTHORITY_VIOLATION')
    need(row['terminal_reducer'] == POLICY['authority']['terminal_reducer'], 'TERMINAL_AUTHORITY_MISMATCH')
    digest(row['cohort_digest']); digest(row['training_scope_digest']); token(row['source_mapping_version'])
    need(row['training_scope_digest'] in authorized_training, 'TRAINING_SCOPE_UNVERIFIED')
    return True

def partition(rows, **kwargs):
    accepted, quarantine, seen, by_id = [], [], {}, {}
    conflicts, id_conflicts = set(), set()
    def drop(key, reason):
        old = seen.pop(key)
        accepted.remove(old)
        rid = old['record_id']
        if by_id.get(rid) == key:
            by_id.pop(rid, None)
        quarantine.append({'record_id':rid,'reason_code':reason,'contract_version':POLICY['version']})
        return old
    for row in rows:
        try:
            capture(row, **kwargs)
            key = (row['source_id'],row['slip_id'],row['leg_id'],row['revision'])
            rid = row['record_id']
            if key in conflicts: raise Rejected('CONFLICTING_REVISION')
            if rid in id_conflicts: raise Rejected('IDENTITY_CONFLICT')
            if rid in by_id and by_id[rid] != key:
                # Same grading identity reused under a distinct capture key.
                old_key = by_id[rid]
                conflicts.add(old_key); conflicts.add(key); id_conflicts.add(rid)
                drop(old_key, 'IDENTITY_CONFLICT')
                raise Rejected('IDENTITY_CONFLICT')
            if key in seen:
                if row == seen[key]: continue
                # Both versions are ambiguous. Remove earlier acceptance too.
                conflicts.add(key)
                drop(key, 'CONFLICTING_REVISION')
                raise Rejected('CONFLICTING_REVISION')
            seen[key] = row; by_id[rid] = key; accepted.append(row)
        except Rejected as e:
            rid = row.get('record_id') if type(row) is dict else None
            if not (type(rid) is str and rid.startswith('rec_') and OPAQUE.fullmatch(rid)): rid = None
            quarantine.append({'record_id':rid,'reason_code':str(e),'contract_version':POLICY['version']})
    return accepted, quarantine
