"""Additive preservation of optional verified NBA raw stat fields.

Use only after existing source-specific identity, rights and chronology checks.
Never infer attempts/makes or change an existing exact-stat game log. An adapter
must supply a reviewed key mapping for any non-official source shape.
"""
from collections.abc import Mapping
from .nba_prop_context_research import COMPONENTS, SHOT_KEYS, _num, _shot


def retain_boxscore_context(row, *, field_map=None):
    if not isinstance(row,Mapping): return {}
    names=(*COMPONENTS,*SHOT_KEYS)
    mapping={k:k for k in names} if field_map is None else field_map
    if not isinstance(mapping,Mapping) or len(set(mapping.values()))!=len(mapping): raise ValueError('FIELD_MAP_INVALID')
    result={}
    try:
        components={k:_num(row[mapping[k]],count=True) for k in COMPONENTS}
    except (KeyError,ValueError,TypeError): return result
    result['context_components']=components
    try:
        shots={k:_num(row[mapping[k]],count=True) for k in SHOT_KEYS}
        _shot({'components':components,'shot_profile':shots})
    except (KeyError,ValueError,TypeError): return result
    result['shot_profile']=shots
    return result
