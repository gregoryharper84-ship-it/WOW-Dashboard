import copy
import pytest
from v17.nba_context_history_audit import reconcile_history_snapshot
import test_nba_context_history_audit as history_tests


def fixture():
    f = history_tests.TestHistory(); f.setUp()
    f.kw['season_types']={'regular','cup_final','play_in','postseason'}
    f.pages[0]['season_types']=sorted(f.kw['season_types'])
    # Eleven prior games: original immutable source has only the latest ten.
    extra = copy.deepcopy(f.pages[0]['games'][0]); extra.update(event_id='old', commence_time='2026-10-30T23:00:00Z')
    f.pages[0]['games'].append(extra)
    f.kw['expected_played_event_ids'].append('old')
    packet = dict(pages=f.pages, **{k:v for k,v in f.kw.items() if k not in ('player_id','event_start','decision_as_of')})
    s = dict(captured_at='2026-12-09T22:00:00Z', event_id='NBA:0022601229', source_timestamps={},
        role_status={'player_id':'123','source':'PropLine NBA lineups + player game log + event odds'},
        box_score_log=[dict(game_id='PROPLINE:'+r['event_id'],date=r['commence_time'][:10],minutes=30,
        components={'PTS':20,'REB':7,'AST':5}) for r in f.pages[0]['games'][:10]])
    return s, packet


def run(s,p):
    return reconcile_history_snapshot(s,p,expected_player_id='123',official_start='2026-12-09T23:00:00Z',decision_as_of='2026-12-09T22:10:00Z')


def test_reconciles_full_season_without_mutating_frozen_snapshot():
    s,p=fixture(); old=copy.deepcopy(s); result, coverage=run(s,p)
    assert s==old and len(result['box_score_log'])==11
    assert result['box_score_log'][0]['shot_profile']['FGA']==15
    assert coverage['values']['complete_current_season'] is True
    assert result['source_timestamps']['CONTEXT_HISTORY_AUDIT']=='2026-12-09T21:00:00+00:00'


@pytest.mark.parametrize('fault',['player','source','late','missing_inventory','wrong_id','duplicate','different_pts','different_minutes','different_shots','short_l10','wrong_season','partial_scope'])
def test_rejects_invalid_history_enrichment(fault):
    s,p=fixture()
    if fault=='player': s['role_status']['player_id']='999'
    if fault=='source': s['role_status']['source']='unknown'
    if fault=='late': p['pages'][0]['observed_at']='2026-12-09T22:05:00Z'
    if fault=='missing_inventory': p['expected_played_event_ids']=None
    if fault=='wrong_id': s['box_score_log'][0]['game_id']='PROPLINE:wrong'
    if fault=='duplicate': s['box_score_log'][1]=s['box_score_log'][0]
    if fault=='different_pts': s['box_score_log'][0]['components']['PTS']=25
    if fault=='different_minutes': s['box_score_log'][0]['minutes']=31
    if fault=='different_shots': s['box_score_log'][0]['shot_profile']={'FGA':99}
    if fault=='short_l10': s['box_score_log'].pop()
    if fault=='wrong_season': p['season']='2025-26'
    if fault=='partial_scope': p['season_types']={'regular'}
    with pytest.raises(ValueError): run(s,p)


def test_runtime_rejects_naked_season_attestation_and_accepts_only_audited_copy(monkeypatch):
    from types import SimpleNamespace
    from v17 import nba_prop_context_runtime as runtime
    s,p=fixture()
    s.update(ok=True,code='PROP_EVIDENCE_READY',sport='NBA',player='Fixture Player',stat_type='PRA',
             line=36.5,source_snapshot_id='fixture',can_execute=False)
    req=SimpleNamespace(event_id=s['event_id'],player=s['player'],stat_type='PRA',line=36.5)
    tip=dict(verification_status='PASS',event_id=s['event_id'],source_kind='INDEPENDENT_OFFICIAL_SCHEDULE',
             official_start='2026-12-09T23:00:00Z',observed_at='2026-12-09T21:00:00Z')
    def inspect(snapshot, **kwargs):
        return dict(n=len(snapshot['box_score_log']),context=kwargs['context'],missing=['OTHER_CONTEXT_MISSING'])
    monkeypatch.setattr(runtime,'extract_context',inspect)
    kw=dict(official_tip_receipt=tip,expected_player_id='123',decision_as_of='2026-12-09T22:10:00Z',
            context={'season_coverage':{'values':{'complete_current_season':True}}})
    raw=runtime.inspect_research_context(s,req,**kw)
    assert raw['status']=='HOLD' and raw['context_report']['n']==10
    assert 'season_coverage' not in raw['context_report']['context']
    audited=runtime.inspect_research_context(s,req,history_packet=p,**kw)
    assert audited['status']=='HOLD' and audited['context_report']['n']==11
    assert audited['context_report']['context']['season_coverage']['source']=='AUDITED_PROPLINE_HISTORY_RESEARCH_ONLY'
    assert len(s['box_score_log'])==10 and audited['rank_eligible'] is False
    p['pages'][0]['observed_at']='2026-12-09T22:05:00Z'
    invalid=runtime.inspect_research_context(s,req,history_packet=p,**kw)
    assert invalid['missing']==['CONTEXT_EVIDENCE_INVALID'] and invalid['context_report'] is None
