"""NBA-only, dormant producer composition for incident #1950.

Dependencies and authorization are server configuration, never request fields.
No HTTP collector, source grant, scoring, or publication authority is added.
The loader must return the original permitted scoreboard response bytes and
capture metadata, not a projection or a request-supplied manifest.
"""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from typing import Mapping

MAX_CAPTURE_BYTES = 4 * 1024 * 1024


def _time(value):
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.utcoffset() is None:
        raise ValueError('NBA_FROZEN_SOURCE_NOT_PREGAME')
    return parsed.astimezone(timezone.utc)


def _id(value):
    value = str(value or '')
    if not re.fullmatch(r'(?:espn-)?[0-9]+', value):
        raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
    return value.removeprefix('espn-')


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('NBA_RAW_SOURCE_CAPTURE_INVALID')
        out[key] = value
    return out


def _reject_constant(_value):
    raise ValueError('NBA_RAW_SOURCE_CAPTURE_INVALID')


def replay_scoreboard(body, *, expected_sha256, package, source_http_date,
                      capture_time, freeze_time):
    """Derive the existing binder's receipt from actual bytes, not booleans."""
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_CAPTURE_BYTES:
        raise ValueError('NBA_RAW_SOURCE_CAPTURE_INVALID')
    digest = sha256(body).hexdigest()
    if not isinstance(expected_sha256, str) or digest != expected_sha256.strip().lower():
        raise ValueError('NBA_SOURCE_EVENT_REPLAY_NOT_VERIFIED')
    if package.get('sport') != 'NBA' or package.get('status') != 'PASS':
        raise ValueError('NBA_FROZEN_FEATURE_PACKAGE_INVALID')
    tip = _time(package['event_start_time_utc'])
    source, capture, freeze = map(_time, (source_http_date, capture_time, freeze_time))
    if not source <= capture <= freeze < tip:
        raise ValueError('NBA_FROZEN_SOURCE_NOT_PREGAME')
    if (capture-source).total_seconds() > 300:
        raise ValueError('NBA_SOURCE_CLOCK_SKEW_EXCEEDED')
    data = json.loads(body, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(data, Mapping) or not isinstance(data.get('events'), list):
        raise ValueError('NBA_CAPTURE_EVENT_SET_INVALID')
    eid = _id(package['official_event_id'])
    if any(not isinstance(event, Mapping) for event in data['events']):
        raise ValueError('NBA_CAPTURE_EVENT_SET_INVALID')
    matches = [event for event in data['events'] if str(event.get('id')) == eid]
    if len(matches) != 1:
        raise ValueError('NBA_CAPTURE_CANONICAL_EVENT_NOT_UNIQUE')
    event = matches[0]
    competitions = event.get('competitions')
    if not isinstance(competitions, list) or len(competitions) != 1 or not isinstance(competitions[0], Mapping):
        raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
    match = competitions[0]
    if str(match.get('id')) != eid or _time(event.get('date')) != tip or _time(match.get('date')) != tip:
        raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
    status = match.get('status')
    status = status.get('type') if isinstance(status, Mapping) else None
    if not isinstance(status, Mapping) or status.get('state') != 'pre' or status.get('completed') is not False:
        raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
    competitors = match.get('competitors')
    if not isinstance(competitors, list) or len(competitors) != 2:
        raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
    roles = {}
    for item in competitors:
        if not isinstance(item, Mapping) or item.get('homeAway') not in ('home','away') or item['homeAway'] in roles or not isinstance(item.get('team'), Mapping):
            raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
        roles[item['homeAway']] = _id(item['team'].get('id'))
    if roles != {'home':_id(package['home_team_id']), 'away':_id(package['away_team_id'])} or roles['home'] == roles['away']:
        raise ValueError('NBA_CAPTURE_EVENT_IDENTITY_MISMATCH')
    manifest = {'sport':'NBA','disposition':'RAW_SOURCE_CAPTURE_ONLY',
                'raw_sha256':digest,'source_http_date':source.isoformat(),
                'capture_host_clock_utc':capture.isoformat(),
                'events_pregame_eligible':[{'event_id':eid,'event_start_utc':tip.isoformat(),
                                            'state':'pre','home':{'team_id':roles['home']},
                                            'away':{'team_id':roles['away']}}]}
    receipt = {'status':'RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS','raw_sha256':digest,
               'independent_timestamp_attestation':'NOT_ESTABLISHED'}
    return manifest, receipt


def _default_unavailable_lineup_evidence():
    return {
        'injury_report': {'status': 'UNAVAILABLE'},
        'expected_starters_rotation': 'UNAVAILABLE',
    }


def _replay_optional_personnel(personnel_capture, *, package, freeze_time):
    if not isinstance(personnel_capture, Mapping):
        return _default_unavailable_lineup_evidence()
    summary = personnel_capture.get('summary')
    injuries = personnel_capture.get('injuries')
    required = {'body', 'sha256', 'source_http_date', 'capture_time'}
    if (
        not isinstance(summary, Mapping)
        or not isinstance(injuries, Mapping)
        or not required <= summary.keys()
        or not required <= injuries.keys()
    ):
        return _default_unavailable_lineup_evidence()
    from v17.nba_personnel_hydration_loader import replay_personnel

    try:
        return replay_personnel(
            summary['body'],
            injuries['body'],
            expected_summary_sha256=summary['sha256'],
            expected_injuries_sha256=injuries['sha256'],
            package=package,
            summary_source_http_date=summary['source_http_date'],
            summary_capture_time=summary['capture_time'],
            injuries_source_http_date=injuries['source_http_date'],
            injuries_capture_time=injuries['capture_time'],
            freeze_time=freeze_time,
        )
    except Exception:
        return _default_unavailable_lineup_evidence()


def _merge_confirmed_rotation(lineup_evidence, lineups_capture, *, package, freeze_time):
    """Add PropLine confirmed starters (#1950) only on top of a CURRENT injury report.

    Never downgrades or replaces an ESPN-confirmed rotation, never touches the
    injury report, and moves the material-update timestamp only forward to the
    verified capture time (which is <= the freeze by construction).
    """
    injury = lineup_evidence.get('injury_report') if isinstance(lineup_evidence, Mapping) else None
    if (not isinstance(lineups_capture, Mapping)
            or not isinstance(injury, Mapping) or injury.get('status') != 'CURRENT'
            or str(lineup_evidence.get('expected_starters_rotation') or '').upper() == 'CONFIRMED'):
        return lineup_evidence
    required = {'body', 'sha256', 'source_http_date', 'capture_time'}
    if not required <= lineups_capture.keys():
        return lineup_evidence
    from v17.nba_propline_lineup_loader import replay_propline_rotation
    replay = replay_propline_rotation(
        lineups_capture['body'], expected_sha256=lineups_capture['sha256'], package=package,
        source_http_date=lineups_capture['source_http_date'],
        capture_time=lineups_capture['capture_time'], freeze_time=freeze_time)
    merged = {**lineup_evidence, 'rotation_receipt': replay.get('rotation_receipt')}
    if replay.get('expected_starters_rotation') != 'CONFIRMED':
        return merged
    try:
        latest = max(_time(lineup_evidence.get('latest_material_update_timestamp')),
                     _time(replay['latest_material_update_timestamp']))
    except (TypeError, ValueError, OverflowError, KeyError):
        return lineup_evidence
    return {**merged, 'expected_starters_rotation': 'CONFIRMED',
            'latest_material_update_timestamp': latest.isoformat()}


def assemble_hydration(db, req, *, source_authorized, load_capture,
                       build_features, bind_features, attest_features,
                       clock=lambda: datetime.now(timezone.utc),
                       required_attestation_policy=None,
                       personnel_authorized=False,
                       load_personnel=None,
                       observe_lineups=None,
                       load_lineups=None):
    """Compose trusted server dependencies; no source = no usable package.

    Production composition must bind build_features to the existing canonical
    NBA builder, bind_features to bind_nba_frozen_source_to_features and
    attest_features to attest_bound_source_features. These are deliberately
    injectable for isolated tests; they must never be exposed as request fields.
    Personnel/lineup evidence stays UNAVAILABLE unless personnel_authorized is
    explicitly True and a server-owned load_personnel capture verifies replay.
    """
    if source_authorized is not True or not callable(load_capture):
        return None
    package = build_features(db, req)
    if (_id(getattr(req, "official_event_id", None)) != _id(package.get("official_event_id"))
            or _time(getattr(req, "event_start_time_utc", None)) != _time(package.get("event_start_time_utc"))):
        raise ValueError("NBA_CAPTURE_EVENT_IDENTITY_MISMATCH")
    capture = load_capture(package)
    if not isinstance(capture, Mapping) or not {'body', 'sha256', 'source_http_date', 'capture_time'} <= capture.keys():
        return None
    personnel_capture = None
    if personnel_authorized is True and callable(load_personnel):
        try:
            personnel_capture = load_personnel(package)
        except Exception:
            personnel_capture = None
    lineups_capture = None
    if personnel_authorized is True and personnel_capture is not None and callable(load_lineups):
        try:
            lineups_capture = load_lineups(package)
        except Exception:
            lineups_capture = None
    freeze = _time(clock())
    manifest, replay = replay_scoreboard(capture['body'], expected_sha256=capture['sha256'],
                                         package=package, source_http_date=capture['source_http_date'],
                                         capture_time=capture['capture_time'], freeze_time=freeze)
    bound = bind_features(package, capture_manifest=manifest, replay_receipt=replay,
                          feature_freeze_timestamp=freeze.isoformat())
    bound = {**bound, 'feature_audit': {
        **bound['feature_audit'], 'source_capture_timestamp': manifest['capture_host_clock_utc'],
    }}
    # Freeze the exact bound feature payload and event identity before the
    # attester runs, including protection against in-place mutation.
    identity_fields = ("sport", "official_event_id", "event_start_time_utc",
                       "home_team_id", "away_team_id", "feature_schema_version",
                       "source_snapshot_id", "source_snapshot_timestamp")
    def signature(value):
        audit = value.get("feature_audit")
        lineage = ({key: audit.get(key) for key in ("source_capture_timestamp",
                    "feature_timestamp", "dataset_id")} if isinstance(audit, Mapping) else None)
        return json.dumps({"identity": {k: value.get(k) for k in identity_fields},
                           "features": value.get("features"), "lineage": lineage},
                          sort_keys=True, separators=(",", ":"), allow_nan=False)
    bound_signature = signature(bound)
    attested = attest_features(db, bound)
    if not isinstance(attested, Mapping) or signature(attested) != bound_signature:
        return None
    audit = attested.get('feature_audit')
    if not isinstance(audit, Mapping):
        return None
    if audit.get('timestamp_attestation') != 'VERIFIED' or not audit.get('timestamp_attestation_id') or audit.get('source_replay_status') != replay['status'] or attested.get('source_snapshot_id') != 'sha256:'+manifest['raw_sha256']:
        return None
    # A retry of the exact frozen observation retains its original DB receipt.
    # Never use an old receipt to attest a new freeze or manufacture a timestamp.
    try:
        as_of = _time(audit.get('as_of'))
        if required_attestation_policy is not None and (
            audit.get('timestamp_attestation_policy') != required_attestation_policy
            or _time(audit.get('feature_timestamp')) != freeze
            or as_of < freeze
        ):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    if not _time(capture['capture_time']) <= as_of < _time(package['event_start_time_utc']):
        return None
    lineup_evidence = (
        _replay_optional_personnel(personnel_capture, package=package, freeze_time=freeze)
        if personnel_authorized is True and personnel_capture is not None
        else _default_unavailable_lineup_evidence()
    )
    lineup_evidence = _merge_confirmed_rotation(lineup_evidence, lineups_capture,
                                                package=package, freeze_time=freeze)
    result = {**attested, 'feature_audit':{**audit,'server_owned':True},
              'probability_publishable':False,'rank_eligible':False,'can_execute':False}
    if personnel_authorized is True and callable(observe_lineups):
        # Observe-only (#1950), after the freeze and every evidence check, on a
        # deep copy: the probe cannot shift chronology, mutate the package or
        # reach lineup_evidence. Production runs it off the request thread.
        try:
            observe_lineups(deepcopy(dict(package)))
        except Exception:
            pass
    return {'feature_package':result,'source_snapshot_id':result['source_snapshot_id'],
            'lineup_evidence':lineup_evidence}


def _active_nba_fit_regime(db):
    """Return the active certified NBA season-reset regime, or None to fall back.

    Only a currently certified W3RESET artifact selects the season-reset
    producer. Registry outages, legacy pairs and W3STD pairs keep the existing
    cumulative PR #1511 builder. A certified version with an unknown or ambiguous
    regime raises its typed code; the scorer reports it as MODEL_OUTPUT_INVALID.
    """
    from nba_fit_corpus_window import is_season_reset
    from v17.fitted_team_event_certification import resolve_certification
    from v17.nba_fit_regime_identity import strict_fit_regime_for_version

    try:
        certification = resolve_certification(db, sport="NBA", league_scope="NBA")
    except Exception:
        return None
    regime = strict_fit_regime_for_version(getattr(certification, "model_version", None))
    return regime if is_season_reset(regime) else None


def hydrate_nba_features(db, req, *, source_authorized, load_capture,
                         personnel_authorized=False, load_personnel=None):
    """Candidate entry point for a future server-owned event_api registration.

    Do not register until the existing approved capture loader and writer
    admission are verified. No request property can supply the loader or grant.
    """
    if source_authorized is not True or not callable(load_capture):
        return None
    from v17.basketball_team_event_forward_features import (
        hydrate_current_basketball_features, bind_nba_frozen_source_to_features,
    )

    from v17.source_capture_attestation import NBA_OBSERVATION_POLICY

    def build(db, req):
        home_alias, away_alias = getattr(req, "_canonical_nba_team_aliases", None) or (
            req.home_team, req.away_team
        )
        regime = _active_nba_fit_regime(db)
        if regime is not None:
            from v17.nba_current_pregame_features import hydrate_nba_regime_current_features

            return hydrate_nba_regime_current_features(
                db, event_start_time=req.event_start_time_utc,
                home_team_alias=home_alias, away_team_alias=away_alias,
                event_id=req.official_event_id, fit_regime=regime,
            )
        return hydrate_current_basketball_features(
            db, sport='NBA', event_start_time=req.event_start_time_utc,
            home_team_alias=home_alias, away_team_alias=away_alias,
            event_id=req.official_event_id,
        )

    return assemble_hydration(db, req, source_authorized=source_authorized,
                              load_capture=load_capture, build_features=build,
                              bind_features=bind_nba_frozen_source_to_features,
                              attest_features=_attest_nba_observation,
                              required_attestation_policy=NBA_OBSERVATION_POLICY,
                              personnel_authorized=personnel_authorized,
                              load_personnel=load_personnel,
                              observe_lineups=_observe_propline_lineups,
                              load_lineups=_load_propline_lineups)


def _load_propline_lineups(package):
    from v17.nba_propline_lineup_loader import load_propline_lineups_capture
    return load_propline_lineups_capture(package)


def _observe_propline_lineups(package):
    from threading import Thread
    from v17.nba_propline_lineup_probe import observe_nba_propline_lineups
    Thread(target=observe_nba_propline_lineups, args=(package,),
           name="wow-nba-propline-lineup-probe", daemon=True).start()


def _attest_nba_observation(db, package, *, now=None):
    from v17.source_capture_attestation import attest_bound_source_features
    return attest_bound_source_features(db, package, now=now, use_nba_observation=True)
