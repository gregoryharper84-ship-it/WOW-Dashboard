from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI

from v17 import nba_prop_evidence_control_plane as subject
from v17.nba_prop_auto_hydration import NBA_OFFICIAL_SOURCE_RIGHTS_MISSING

NOW = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)


def test_missing_official_source_rights_are_data_unobtainable_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(subject, "nba_prop_pregame_sources_ready", lambda: False)
    calls: list[dict] = []

    def forbid_inner(**kwargs):
        calls.append(kwargs)
        raise AssertionError("daily acquisition must not run without rights")

    monkeypatch.setattr(subject, "_run_daily_nba_acquisition", forbid_inner)
    result = subject.acquire_nba_forward_evidence_batch(
        subject.NBAForwardEvidenceRequest(
            requested_date="2026-12-05",
            candidate_offset=0,
            max_candidates=8,
        ),
        db=object(),
        now=NOW,
        http_get=lambda *_a, **_k: object(),
    )

    assert calls == []
    assert result["status"] == "DATA_UNOBTAINABLE"
    assert result["blockers"] == [NBA_OFFICIAL_SOURCE_RIGHTS_MISSING]
    assert result["rights_ready"] is False
    assert result["attempted"] == 0
    assert result["persisted"] == 0
    assert result["probability_publishable"] is False
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False
    assert result["can_execute"] is False
    assert result["stat_types"] == list(subject.STAT_TYPES)


def test_ready_rights_delegate_to_daily_nba_acquisition(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(subject, "nba_prop_pregame_sources_ready", lambda: True)
    seen: dict[str, object] = {}

    def fake_inner(*, db, requested_date, requested_timezone, max_candidates, now, http_get):
        seen.update(
            {
                "requested_date": requested_date,
                "requested_timezone": requested_timezone,
                "max_candidates": max_candidates,
                "now": now,
            }
        )
        return {
            "status": "COMPLETED",
            "attempted": 2,
            "hydrated": 2,
            "persisted": 2,
            "held": 0,
            "snapshot_write_failed": 0,
            "blockers": [],
            "total_candidate_routes": 14,
            "candidate_rotation_offset": 0,
            "candidate_source": "NBA_OFFICIAL_CDN_PREGAME_BOXSCORE",
            "line_source": "PRIOR10_MEDIAN_HALF_POINT_DISCOVERY_ONLY",
            "feature_schema_version": "NBA_PROP_FEATURES_V1",
            "receipts": [{"player": "A", "stat_type": "POINTS"}],
            "can_execute": True,  # inner drift must not leak into OIDC contract
        }

    monkeypatch.setattr(subject, "_run_daily_nba_acquisition", fake_inner)
    result = subject.acquire_nba_forward_evidence_batch(
        subject.NBAForwardEvidenceRequest(
            requested_date="2026-12-05",
            requested_timezone="America/New_York",
            candidate_offset=3,
            max_candidates=8,
        ),
        db=object(),
        now=NOW,
        http_get=lambda *_a, **_k: object(),
    )

    assert seen == {
        "requested_date": "2026-12-05",
        "requested_timezone": "America/New_York",
        "max_candidates": 8,
        "now": NOW,
    }
    assert result["status"] == "COMPLETED"
    assert result["sport"] == "NBA"
    assert result["candidate_offset"] == 3
    assert result["total_candidates"] == 14
    assert result["window_candidate_n"] == 2
    assert result["attempted"] == 2
    assert result["persisted"] == 2
    assert result["receipts"] == [{"player": "A", "stat_type": "POINTS"}]
    assert result["rights_ready"] is True
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False


def test_install_registers_oidc_route_once():
    app = FastAPI()
    subject.install_nba_prop_forward_evidence_route(
        app, auth_dependency=lambda: None, db_client_fn=lambda: object()
    )
    subject.install_nba_prop_forward_evidence_route(
        app, auth_dependency=lambda: None, db_client_fn=lambda: object()
    )
    paths = [getattr(route, "path", None) for route in app.router.routes]
    assert paths.count(subject.ROUTE_PATH) == 1
