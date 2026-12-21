"""Fail-closed seam between the validated prop RPC and a contextual challenger.

Not terminal authority. Official tip and context are injected by the authorized
source adapter; never infer official time from the sportsbook offer timestamp.
"""
from .nba_prop_context_research import extract_context
from .nba_context_history_audit import reconcile_history_snapshot


def inspect_research_context(evidence, req, *, official_tip_receipt=None, expected_player_id=None, context=None, decision_as_of, availability_max_age_seconds=None, history_packet=None):
    result={'status':'HOLD','missing':[], 'context_report':None, 'can_execute':False, 'rank_eligible':False,'probability_publishable':False}
    if evidence.get('ok') is not True or evidence.get('code')!='PROP_EVIDENCE_READY' or evidence.get('can_execute') is not False:
        result['missing']=['CANONICAL_RPC_EVIDENCE_NOT_READY']; return result
    if (evidence.get('sport')!='NBA' or evidence.get('event_id')!=req.event_id or evidence.get('player')!=req.player or evidence.get('stat_type')!=req.stat_type or str(evidence.get('source_snapshot_id',''))==''):
        result['missing']=['CANONICAL_RPC_IDENTITY_MISMATCH']; return result
    if not official_tip_receipt or official_tip_receipt.get('verification_status')!='PASS' or official_tip_receipt.get('event_id')!=req.event_id or official_tip_receipt.get('source_kind')!='INDEPENDENT_OFFICIAL_SCHEDULE':
        result['missing']=['OFFICIAL_TIP_RECEIPT_MISSING_OR_INVALID']; return result
    if not expected_player_id:
        result['missing']=['INDEPENDENT_PLAYER_ID_MISSING']; return result
    try:
        from .nba_prop_context_research import _ts
        if _ts(official_tip_receipt['observed_at'])>_ts(decision_as_of): raise ValueError('OFFICIAL_TIP_RECEIPT_LATE')
        # The active PropLine producer freezes L10, not a complete season.
        # Never let an unattested season boolean relabel this finite sample.
        context = dict(context or {})
        role = evidence.get('role_status') or {}
        if role.get('source') == 'PropLine NBA lineups + player game log + event odds' or history_packet is not None:
            context.pop('season_coverage', None)
            if history_packet is not None:
                evidence, coverage = reconcile_history_snapshot(evidence, history_packet,
                    expected_player_id=expected_player_id, official_start=official_tip_receipt['official_start'],
                    decision_as_of=decision_as_of)
                context['season_coverage'] = coverage
        report=extract_context(evidence,expected_event_id=req.event_id,expected_player_id=expected_player_id,official_start=official_tip_receipt['official_start'],decision_as_of=decision_as_of,expected_stat=req.stat_type,expected_line=req.line,context=context,availability_max_age_seconds=availability_max_age_seconds)
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError) as exc:
        result['missing']=['CONTEXT_EVIDENCE_INVALID']; return result
    result['context_report']=report; result['missing']=report['missing']; result['status']='CONTEXT_READY_RESEARCH_ONLY' if not report['missing'] else 'HOLD'
    return result


def evaluate_contextual_challenger(evidence, req, *, decision_as_of, trusted_context_loader=None):
    """Optional internal bridge dependency, never request-provided context.

    The default path is a typed hold, not an exception or a replacement for the
    existing uncalibrated candidate. The caller owns source authentication.
    """
    base={'status':'HOLD','missing':[], 'score':None, 'can_execute':False,'rank_eligible':False,'probability_publishable':False}
    if trusted_context_loader is None:
        base['missing']=['CONTEXT_SOURCE_ADAPTER_UNAVAILABLE'];return base
    try:
        from .nba_prop_context_challenger import digest, score_context
        packet=trusted_context_loader(evidence,req,decision_as_of)
        report=inspect_research_context(evidence,req,official_tip_receipt=packet.get('official_tip_receipt'),expected_player_id=packet.get('expected_player_id'),context=packet.get('context'),decision_as_of=decision_as_of,availability_max_age_seconds=packet.get('availability_max_age_seconds'),history_packet=packet.get('history_packet'))
        if report['status']!='CONTEXT_READY_RESEARCH_ONLY':
            base['missing']=report['missing'];return base
        artifact=packet.get('artifact'); artifact_digest=packet.get('artifact_sha256')
        if not artifact or not artifact_digest:
            base['missing']=['CONTEXT_ARTIFACT_UNAVAILABLE'];return base
        if digest(artifact)!=artifact_digest:
            base['missing']=['CONTEXT_ARTIFACT_DIGEST_MISMATCH'];return base
        score=score_context(artifact,report['context_report'],line=float(req.line),stat_type=req.stat_type,direction=req.direction)
        base.update(status='RESEARCH_ONLY_UNCALIBRATED',score=score,artifact_sha256=artifact_digest)
    except Exception:
        # Research challenger failure cannot change the existing lane's output.
        base['missing']=['CONTEXT_CHALLENGER_UNAVAILABLE_OR_INVALID']
    return base
