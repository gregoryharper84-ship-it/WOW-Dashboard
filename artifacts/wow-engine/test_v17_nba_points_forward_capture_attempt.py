"""NBA POINTS forward capture attempt proofs — no invented book lines."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17 import nba_official_source_rights as rights
from v17 import nba_prop_auto_hydration as hydration
from v17.nba_points_forward_capture_attempt import (
    CANDIDATE_VERSION,
    attempt_nba_points_forward_capture,
)

NOW = datetime(2026, 12, 7, 18, tzinfo=timezone.utc)
SOURCE_URLS = {
    hydration.PREGAME_SCHEDULE: hydration.NBA_SCHEDULE_URL,
    hydration.PREGAME_BOXSCORE: hydration.NBA_BOXSCORE_URL_TEMPLATE.format(game_id="0022600311"),
    hydration.PREGAME_GAMELOG: (
        hydration.NBA_PLAYER_GAMELOG_URL
        + "?PlayerID=203999&Season=2026-27&SeasonType=Regular+Season&LeagueID=00"
    ),
}


def _permit(purpose, url):
    return rights.NBAOfficialSourcePermit(
        purpose=purpose, receipt_id="TEST-SYNTHETIC:/nba-forward-capture",
        exact_urls=(url,), valid_from=NOW - timedelta(minutes=1),
        valid_until=NOW + timedelta(minutes=1), revoked=False,
        automated_fetch=True, retention=True, derived_modeling=True,
    )


@pytest.fixture
def offline_transport(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, json={"leagueSchedule": {"gameDates": []}})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(rights, "_utc_now", lambda: NOW)
    monkeypatch.setattr(rights, "_REVIEWED_PERMITS", ())
    return calls


@pytest.mark.parametrize("missing", [None, *SOURCE_URLS])
def test_live_probe_requires_all_pregame_rights_before_any_http(monkeypatch, offline_transport, missing):
    if missing is not None:
        monkeypatch.setattr(rights, "_REVIEWED_PERMITS", tuple(
            _permit(purpose, url) for purpose, url in SOURCE_URLS.items() if purpose != missing
        ))
    body = attempt_nba_points_forward_capture(source_head_sha="c" * 40)
    assert offline_transport == []
    assert body["typed_blockers"][0] == hydration.NBA_OFFICIAL_SOURCE_RIGHTS_MISSING
    probe = body["capture_attempt"]
    assert probe["schedule_probe"]["status"] == "BLOCKED"
    assert probe["schedule_probe"]["code"] == hydration.NBA_OFFICIAL_SOURCE_RIGHTS_MISSING
    assert "raw_cdn_schedule_http_status" not in probe
    assert body["authorized_alternatives_tried"] == ["nba_prop_pregame_sources_ready"]
    assert body["genuine_points_pregame_snapshot"] is False
    assert body["probability_publishable"] is False
    assert body["can_execute"] is False


@pytest.mark.parametrize("stat", ["POINTS", "REBOUNDS", "ASSISTS", "PRA"])
def test_each_prop_route_rejects_missing_rights_before_hydration(offline_transport, stat):
    with pytest.raises(hydration.NBAPropHydrationError) as caught:
        hydration.hydrate_nba_prop_evidence(
            player="Nikola Jokic", stat_type=stat,
            event_start_time=(NOW + timedelta(hours=6)).isoformat(), now=NOW,
        )
    assert caught.value.code == hydration.NBA_OFFICIAL_SOURCE_RIGHTS_MISSING
    assert offline_transport == []


def test_authorized_probe_uses_only_governed_request(monkeypatch, offline_transport):
    monkeypatch.setattr(rights, "_REVIEWED_PERMITS", tuple(
        _permit(purpose, url) for purpose, url in SOURCE_URLS.items()
    ))
    body = attempt_nba_points_forward_capture(source_head_sha="d" * 40)
    assert len(offline_transport) == 1
    url, kwargs = offline_transport[0]
    assert url == hydration.NBA_SCHEDULE_URL
    assert kwargs["follow_redirects"] is False
    assert body["capture_attempt"]["schedule_probe"]["status"] == "REQUEST_SUCCEEDED"
    assert body["authorized_alternatives_tried"] == [
        "nba_prop_pregame_sources_ready",
        "NBA CDN schedule via nba_prop_auto_hydration._request_json",
    ]
    assert body["genuine_points_pregame_snapshot"] is False
    assert body["shadow_scoring_receipt"] is None
    assert body["certification_status"] == "NOT_CERTIFIED"
    assert body["probability_publishable"] is False
    assert body["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert body["can_execute"] is False


@pytest.mark.parametrize("failure", ["RIGHTS_REVOKED", "HTTP_403", "TRANSPORT_ERROR"])
def test_governed_denial_never_falls_back_to_raw_http(monkeypatch, offline_transport, failure):
    monkeypatch.setattr(rights, "_REVIEWED_PERMITS", tuple(
        _permit(purpose, url) for purpose, url in SOURCE_URLS.items()
    ))
    if failure == "RIGHTS_REVOKED":
        ready = hydration.nba_prop_pregame_sources_ready

        def revoke_after_readiness():
            result = ready()
            monkeypatch.setattr(rights, "_REVIEWED_PERMITS", ())
            return result

        monkeypatch.setattr(hydration, "nba_prop_pregame_sources_ready", revoke_after_readiness)
    else:
        def denied(url, **kwargs):
            offline_transport.append((url, kwargs))
            if failure == "TRANSPORT_ERROR":
                raise httpx.ConnectError("offline transport fixture")
            return httpx.Response(403)

        monkeypatch.setattr(httpx, "get", denied)
    body = attempt_nba_points_forward_capture(source_head_sha="e" * 40)
    expected = (
        hydration.NBA_OFFICIAL_SOURCE_RIGHTS_MISSING
        if failure == "RIGHTS_REVOKED" else "NBA_SCHEDULE_UNAVAILABLE"
    )
    assert body["typed_blockers"][0] == expected
    assert body["capture_attempt"]["schedule_probe"]["code"] == expected
    assert len(offline_transport) == int(failure != "RIGHTS_REVOKED")
    assert "raw_cdn_schedule_http_status" not in body["capture_attempt"]
    assert "raw CDN schedule GET" not in body["authorized_alternatives_tried"]


def test_disabled_probe_does_not_claim_live_requests(offline_transport):
    body = attempt_nba_points_forward_capture(source_head_sha="f" * 40, live_probe=False)
    assert offline_transport == []
    assert body["attempt_class"] == "OFFLINE_STATUS_ONLY"
    assert body["authorized_alternatives_tried"] == []
    assert body["capture_attempt"]["schedule_probe"] == {"status": "NOT_RUN"}


def test_capture_attempt_preserves_rights_and_absence_blockers_without_live_net():
    body = attempt_nba_points_forward_capture(
        source_head_sha="a" * 40,
        prop_evidence_snapshots_nba=0,
        forward_evidence_captures_nba=0,
        live_probe=False,
    )
    assert body["fitted_artifact"]["model_artifact_version"] == CANDIDATE_VERSION
    assert body["authentic_historical_offers_invented"] is False
    assert body["prospective_certification_eligible"] is False
    assert body["can_execute"] is False
    blockers = body["typed_blockers"]
    assert "NBA_PROP_EVIDENCE_SNAPSHOTS_ABSENT" in blockers
    assert "NBA_FORWARD_EVIDENCE_CAPTURES_ABSENT" in blockers
    assert "NBA_AUTHENTIC_BOOK_LINE_FEED_ABSENT" in blockers
    assert body["capture_attempt"]["discovery_half_point_lines_are_not_authentic_offers"] is True
    assert len(body["receipt_sha256"]) == 64


def test_nonzero_counts_drop_absence_blockers():
    body = attempt_nba_points_forward_capture(
        source_head_sha="b" * 40,
        prop_evidence_snapshots_nba=3,
        forward_evidence_captures_nba=2,
        live_probe=False,
    )
    assert "NBA_PROP_EVIDENCE_SNAPSHOTS_ABSENT" not in body["typed_blockers"]
    assert "NBA_FORWARD_EVIDENCE_CAPTURES_ABSENT" not in body["typed_blockers"]
    assert "NBA_AUTHENTIC_BOOK_LINE_FEED_ABSENT" in body["typed_blockers"]
