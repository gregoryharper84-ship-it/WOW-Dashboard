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
    return calls


def test_live_probe_attempts_fixed_source_without_permit(monkeypatch, offline_transport):
    body = attempt_nba_points_forward_capture(source_head_sha="c" * 40)
    assert len(offline_transport) == 1
    assert offline_transport[0][0] == hydration.NBA_SCHEDULE_URL
    assert body["capture_attempt"]["schedule_probe"]["status"] == "REQUEST_SUCCEEDED"
    assert body["capture_attempt"]["source_adapter_enabled"] is True
    assert "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING" not in body["typed_blockers"]
    assert body["genuine_points_pregame_snapshot"] is False
    assert body["probability_publishable"] is False
    assert body["can_execute"] is False


@pytest.mark.parametrize("stat", ["POINTS", "REBOUNDS", "ASSISTS", "PRA"])
def test_each_prop_route_attempts_source_without_permit(monkeypatch, offline_transport, stat):
    monkeypatch.setattr(
        hydration, "_schedule_candidates",
        lambda event_start, http_get: [{"gameId": "0022600311"}],
    )
    with pytest.raises(hydration.NBAPropHydrationError) as caught:
        hydration.hydrate_nba_prop_evidence(
            player="Nikola Jokic", stat_type=stat,
            event_start_time=(NOW + timedelta(hours=6)).isoformat(), now=NOW, http_get=httpx.get,
        )
    assert caught.value.code != "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
    assert offline_transport


def test_provider_http_failure_is_reported_without_rights_gate(monkeypatch, offline_transport):
    def denied(url, **kwargs):
        offline_transport.append((url, kwargs))
        return httpx.Response(403)
    monkeypatch.setattr(httpx, "get", denied)
    body = attempt_nba_points_forward_capture(source_head_sha="e" * 40)
    assert body["capture_attempt"]["schedule_probe"]["code"] == "NBA_SCHEDULE_UNAVAILABLE"
    assert "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING" not in body["typed_blockers"]
    assert len(offline_transport) == 1


def test_disabled_probe_does_not_claim_live_requests(offline_transport):
    body = attempt_nba_points_forward_capture(source_head_sha="f" * 40, live_probe=False)
    assert offline_transport == []
    assert body["attempt_class"] == "OFFLINE_STATUS_ONLY"
    assert body["authorized_alternatives_tried"] == []
    assert body["capture_attempt"]["schedule_probe"] == {"status": "NOT_RUN"}


def test_capture_attempt_preserves_source_and_absence_blockers_without_live_net():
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
