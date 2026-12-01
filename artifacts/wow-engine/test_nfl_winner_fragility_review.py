from copy import deepcopy
from v17.nfl_winner_fragility_review import CHECKS, audit_nfl_fragility

T = '2026-11-29T15:00:00Z'


def fixture():
    evidence = {name: {'official_event_id': 'game', 'participants': ['Home', 'Away'],
                       'available_to_user_at_utc': T, 'source_receipt_id': name,
                       'finding': 'Pregame research fixture', 'state': 'SUPPORTED',
                       'favorite': 'Home', 'underdog': 'Away'} for name in CHECKS}
    for name in ('offensive_reliability', 'defensive_efficiency'):
        evidence[name]['team_window_samples'] = {t: {'season': 11, 'l3': 3, 'l5': 5, 'l10': 10}
                                                 for t in ('home', 'away')}
    return {'market_context': {'favorite': 'Home', 'as_of_utc': T}, 'nfl_fragility_evidence': evidence}


def run(data):
    return audit_nfl_fragility(data, event_id='game', home='Home', away='Away', selected_at=T)


def test_missing_fails_closed():
    result = run({})
    assert result['shortlist_review_required']
    assert all(v == 'UNVERIFIED' for v in result['states'].values())
    assert not result['qualified_upset_prediction'] and result['probability'] is None


def test_two_sided_is_only_hypothesis_and_no_mutation():
    data = fixture()
    before = deepcopy(data)
    result = run(data)
    assert result['upset_research_class'] == 'TWO_SIDED_UPSET_HYPOTHESIS'
    assert result['shortlist_review_required'] and not result['qualified_upset_prediction']
    assert not result['can_execute'] and data == before


def test_cleveland_style_vulnerability_does_not_promote_underdog():
    data = fixture()
    data['nfl_fragility_evidence']['underdog_exploitation']['state'] = 'UNKNOWN'
    data['nfl_fragility_evidence']['offensive_reliability']['state'] = 'NOT_SUPPORTED'
    result = run(data)
    assert result['upset_research_class'] == 'FAVORITE_VULNERABILITY_ONLY'
    assert 'NFL_OFFENSIVE_RELIABILITY_REVIEW' in result['warnings']
    assert 'NFL_COMPRESSED_SCORING_REVIEW' in result['warnings']


def test_wrong_event_future_receipt_and_malformed_sample_rejected():
    data = fixture()
    rows = data['nfl_fragility_evidence']
    rows['favorite_failure']['official_event_id'] = 'other'
    rows['weather']['available_to_user_at_utc'] = '2026-11-29T16:00:00Z'
    rows['special_teams']['source_receipt_id'] = ''
    rows['defensive_efficiency']['team_window_samples']['home']['l10'] = True
    result = run(data)
    assert all(result['states'][k] == 'UNVERIFIED' for k in
               ('favorite_failure', 'weather', 'special_teams', 'defensive_efficiency'))
    assert result['upset_research_class'] == 'UPSET_NOT_ESTABLISHED'


def test_wrong_or_stale_favorite_never_creates_upset_hypothesis():
    for market in ({'favorite': 'Third', 'as_of_utc': T},
                   {'favorite': 'Home', 'as_of_utc': '2026-11-28T15:00:00Z'}):
        data = fixture()
        data['market_context'] = market
        result = run(data)
        assert result['upset_research_class'] == 'UPSET_NOT_ESTABLISHED'
        assert 'NFL_FRAGILITY_MARKET_ROLE_UNVERIFIED' in result['warnings']


def test_unknown_and_conflicting_qb_evidence_requires_review():
    data = fixture()
    data['nfl_fragility_evidence']['qb_replacement']['state'] = 'CONTRADICTORY'
    assert 'NFL_FRAGILITY_EVIDENCE_REVIEW:qb_replacement' in run(data)['warnings']
