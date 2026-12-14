from dataclasses import replace
import pytest
from v17.underdog_upset_research import (AXES, SPORTS, EventIdentity, MarketRoleEvidence,
                                        AxisEvidence, classify_underdog_research)

UPDATE='2026-12-13T12:00:00Z'
CAP='2026-12-13T12:01:00Z'
FREEZE='2026-12-13T12:10:00Z'
START='2026-12-13T18:00:00Z'


def setup(sport='NFL', draw=None, flags=(True,True,True,False,True)):
    e=EventIdentity(sport,'evt','OUTRIGHT_WINNER','FULL_EVENT','exact-settlement',
                    ('fav','dog') + ((draw,) if draw else ()),('fav','dog'),'THREE_WAY' if draw else 'BINARY',draw)
    role=MarketRoleEvidence(e,'fav','dog','UNDERDOG',CAP,CAP,'role-r',True)
    axes={a:AxisEvidence(e,'fav','dog',a,'SUPPORTED' if b else 'NOT_SUPPORTED',CAP,CAP,'r-'+a,'evidence') for a,b in zip(AXES,flags)}
    return dict(identity=e,selection_id='dog',decision_at=FREEZE,event_start=START,
                latest_material_update=UPDATE,role=role,axes=axes)


def run(**kw):
    result=classify_underdog_research(**kw)
    assert result['probability'] is None and result['calibrated_lower_bound'] is None
    for key in ('rank_eligible','qualified_upset_prediction','automatic_pick_promotion','probability_mutated','can_execute'):
        assert result[key] is False
    assert result['market_value_status']=='SEPARATE_EXISTING_DIAGNOSTIC_REQUIRED'
    return result


@pytest.mark.parametrize('sport',sorted(SPORTS))
def test_all_sports(sport):
    x=run(**setup(sport))
    assert x['market_role']=='UNDERDOG'
    assert x['upset_research_class']=='TWO_SIDED_UPSET_HYPOTHESIS'


@pytest.mark.parametrize('flags,label',[
 ((True,True,True,False,True),'TWO_SIDED_UPSET_HYPOTHESIS'),
 ((True,False,False,False,True),'COMPETITIVE_UNDERDOG_HYPOTHESIS'),
 ((False,True,False,True,True),'VOLATILITY_DEPENDENT_UPSET_HYPOTHESIS'),
 ((False,True,False,False,False),'FAVORITE_VULNERABILITY_ONLY'),
 ((False,False,False,False,False),'OUTRIGHT_UPSET_HYPOTHESIS_NOT_ESTABLISHED'),
 ((True,True,True,True,True),'VOLATILITY_DEPENDENT_UPSET_HYPOTHESIS'),
 ((True,False,True,False,False),'OUTRIGHT_UPSET_HYPOTHESIS_NOT_ESTABLISHED'),
])
def test_categories(flags,label):
    assert run(**setup(flags=flags))['upset_research_class']==label


@pytest.mark.parametrize('state',['UNKNOWN','CONTRADICTORY','UNVERIFIED'])
def test_uncertain_never_false(state):
    kw=setup(); a=AXES[0]; kw['axes'][a]=replace(kw['axes'][a],state=state)
    assert run(**kw)['upset_research_class']=='UNRESOLVED'


@pytest.mark.parametrize('field,value',[('role_verified',False),('role_verified',1),('receipt_id',''),('role','FAVORITE'),('selection_id','fav'),('captured_at','2026-12-13T11:00:00Z'),('available_at',START),('captured_at','2026-12-13T12:01:00')])
def test_role_fail_closed(field,value):
    kw=setup(); kw['role']=replace(kw['role'],**{field:value}); assert run(**kw)['market_role']=='UNRESOLVED'


@pytest.mark.parametrize('field,value',[('favorite_id','dog'),('selection_id','fav'),('axis','other'),('receipt_id',''),('finding',''),('available_at',START),('assessed_at','2026-12-13T11:59:00Z')])
def test_axis_fail_closed(field,value):
    kw=setup(); a=AXES[0]; kw['axes'][a]=replace(kw['axes'][a],**{field:value}); assert run(**kw)['upset_research_class']=='UNRESOLVED'


def test_missing_axis_keeps_role():
    kw=setup(); kw['axes'].pop(AXES[0]); x=run(**kw); assert x['market_role']=='UNDERDOG' and x['upset_research_class']=='UNRESOLVED'


def test_favorite_not_upset():
    kw=setup(); kw['selection_id']='fav'; kw['role']=replace(kw['role'],selection_id='fav',role='FAVORITE'); assert run(**kw)['upset_research_class']=='NOT_UNDERDOG'


def test_soccer_draw_not_participant_upset():
    kw=setup('SOCCER','draw'); kw['selection_id']='draw'; assert run(**kw)['upset_research_class']=='NOT_PARTICIPANT_UPSET'


def test_draw_favorite_does_not_become_team_favorite():
    kw=setup('SOCCER','draw'); kw['role']=replace(kw['role'],favorite_id='draw'); assert run(**kw)['upset_research_class']=='UNRESOLVED'


def test_soccer_away_dog_with_draw_preserved():
    assert run(**setup('SOCCER','draw'))['upset_research_class']=='TWO_SIDED_UPSET_HYPOTHESIS'


def test_incomplete_draw_identity_rejected():
    kw=setup('SOCCER','draw'); kw['identity']=replace(kw['identity'],outcome_ids=('fav','dog')); assert run(**kw)['market_role']=='UNRESOLVED'


def test_no_post_start_or_post_update():
    kw=setup(); kw['decision_at']=START; assert run(**kw)['market_role']=='UNRESOLVED'
    kw=setup(); kw['latest_material_update']=START; assert run(**kw)['market_role']=='UNRESOLVED'


def test_cross_event_receipt_rejected():
    kw=setup(); kw['role']=replace(kw['role'],identity=replace(kw['identity'],event_id='other')); assert run(**kw)['market_role']=='UNRESOLVED'


def test_market_family_rejected():
    kw=setup(); kw['identity']=replace(kw['identity'],market='SPREAD'); assert run(**kw)['market_role']=='UNRESOLVED'


def test_three_way_requires_explicit_draw():
    kw=setup('SOCCER','draw'); kw['identity']=replace(kw['identity'],draw_id=None,outcome_ids=('fav','dog')); assert run(**kw)['market_role']=='UNRESOLVED'


def test_malformed_state_never_throws():
    kw=setup(); a=AXES[0]; kw['axes'][a]=replace(kw['axes'][a],state=[]); assert run(**kw)['upset_research_class']=='UNRESOLVED'


def test_malformed_sport_never_throws():
    kw=setup(); kw['identity']=replace(kw['identity'],sport=[]); assert run(**kw)['market_role']=='UNRESOLVED'


def test_all_fully_observed_boolean_combinations():
    from itertools import product
    for flags in product((False, True),repeat=len(AXES)):
        assert run(**setup(flags=flags))['upset_research_class']!='UNRESOLVED'


@pytest.mark.parametrize('ack,receipt',[(None,None),(UPDATE,None),('2026-12-13T11:59:00Z','recheck'),(START,'recheck'),(UPDATE,True)])
def test_old_evidence_cannot_be_refreshed_by_assessment_timestamp_alone(ack,receipt):
    kw=setup(); a=AXES[0]; kw['axes'][a]=replace(kw['axes'][a],available_at='2026-12-13T11:00:00Z',revalidated_update_at=ack,revalidation_receipt_id=receipt)
    x=run(**kw); assert x['market_role']=='UNDERDOG' and x['upset_research_class']=='UNRESOLVED'
    assert 'RESEARCH_AXIS_MATERIAL_UPDATE_REVALIDATION_REQUIRED:'+a in x['reason_codes']

def test_old_historical_fact_with_update_bound_revalidation_is_preserved():
    kw=setup(); a=AXES[0]; kw['axes'][a]=replace(kw['axes'][a],available_at='2026-12-13T11:00:00Z',revalidated_update_at=UPDATE,revalidation_receipt_id='recheck')
    x=run(**kw); assert x['upset_research_class']=='TWO_SIDED_UPSET_HYPOTHESIS'
    assert x['axis_revalidation_receipt_ids']=={a:'recheck'}

def test_second_material_update_invalidates_first_revalidation():
    kw=setup(); a=AXES[0]; kw['axes'][a]=replace(kw['axes'][a],available_at='2026-12-13T11:00:00Z',revalidated_update_at='2026-12-13T11:50:00Z',revalidation_receipt_id='old-recheck')
    assert run(**kw)['upset_research_class']=='UNRESOLVED'

def test_exhaustive_known_unknown_and_conflicted_axes():
    from itertools import product
    for states in product(('SUPPORTED','NOT_SUPPORTED','UNKNOWN','CONTRADICTORY'),repeat=len(AXES)):
        kw=setup(); kw['axes']={a:replace(kw['axes'][a],state=s) for a,s in zip(AXES,states)}
        x=run(**kw)
        if any(s in ('UNKNOWN','CONTRADICTORY') for s in states):
            assert x['upset_research_class']=='UNRESOLVED'
        else:
            assert x['upset_research_class']!='UNRESOLVED'
