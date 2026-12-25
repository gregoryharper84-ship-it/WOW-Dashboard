"""Regression: Daily can seed governed NFL props without inventing market offers."""

from datetime import datetime, timezone

from v17 import daily_prop_acquisition as daily
from v17 import nfl_prop_evidence_control_plane as nfl

NOW = datetime(2026, 11, 22, 15, tzinfo=timezone.utc)


def _receipt(snapshot_id, state):
    return {
        "event_id": "2026_11_DAL_PHI",
        "event_start_time": "2026-11-22T20:25:00+00:00",
        "sport": "NFL", "player": "Test Player", "stat_type": "RECEIVING_YARDS",
        "source_snapshot_id": snapshot_id, "write_status": state,
        "can_execute": False,
    }


def _batch(attempted=0, persisted=0, held=0, next_offset=None,
           status="COMPLETED", excluded=0, write_failed=0, receipts=None):
    return {
        "status": status, "attempted": attempted, "hydrated": persisted,
        "persisted": persisted, "held": held, "snapshot_write_succeeded": persisted,
        "snapshot_write_failed": write_failed,
        "explicit_prewrite_exclusions": excluded,
        "receipts": list(receipts or []), "blockers": [], "next_offset": next_offset,
        "can_execute": False,
    }


def test_legacy_direct_acquisition_remains_mlb_only(monkeypatch):
    calls = []
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots",
                        lambda **kwargs: calls.append(kwargs) or _batch())
    monkeypatch.setattr(
        nfl, "acquire_nfl_forward_evidence_batch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("NFL_NOT_OPTED_IN")),
    )
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22", requested_timezone="America/Chicago",
        max_candidates=4, now=NOW,
    )
    assert len(calls) == 1
    assert result["can_execute"] is False


def test_nfl_receipts_and_hard_budget_are_reconciled(monkeypatch):
    windows = []
    caches = []

    def acquire(req, **kwargs):
        windows.append((req.candidate_offset, req.max_candidates))
        caches.append(kwargs["_discovery_cache"])
        if req.candidate_offset == 0:
            return _batch(
                attempted=2, persisted=1, held=1, next_offset=2, excluded=1,
                receipts=[
                    _receipt("nfl-snap-1", "SNAPSHOT_WRITE_SUCCEEDED"),
                    _receipt(None, "PREWRITE_EXCLUDED"),
                ],
            )
        return _batch(
            attempted=1, persisted=1, receipts=[_receipt("nfl-snap-2", "SNAPSHOT_WRITE_SUCCEEDED")]
        )

    mlb_budgets = []
    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch", acquire)
    monkeypatch.setattr(
        daily, "_acquire_mlb_daily_prop_snapshots",
        lambda **kwargs: mlb_budgets.append(kwargs["max_candidates"]) or _batch(),
    )
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22", requested_timezone="America/Chicago",
        max_candidates=12, include_nfl=True, now=NOW,
    )
    assert windows == [(0, 6), (2, 10)]
    assert caches[0] is caches[1]  # one source snapshot across both pages
    assert mlb_budgets == [10]
    assert result["attempted"] == 3
    assert result["persisted"] == result["snapshot_write_succeeded"] == 2
    assert result["explicit_prewrite_exclusions"] == 1
    assert result["attempted"] == (
        result["snapshot_write_succeeded"] + result["snapshot_write_failed"]
        + result["explicit_prewrite_exclusions"]
    )
    assert len(result["receipts"]) == 3
    assert all(receipt["can_execute"] is False for receipt in result["receipts"])
    assert {item["source_snapshot_id"] for item in result["receipts"]
            if item["write_status"] == "SNAPSHOT_WRITE_SUCCEEDED"} == {
                "nfl-snap-1", "nfl-snap-2",
            }
    assert result["status"] == "COMPLETED_WITH_SOURCE_BLOCKERS"
    assert result["can_execute"] is False


def test_nfl_discovery_failure_preserves_typed_failure_and_mlb_success(monkeypatch):
    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch",
                        lambda *_args, **_kwargs: {
                            **_batch(status="DATA_UNOBTAINABLE"),
                            "blockers": ["NFL_PROP_DISCOVERY_FAILED:TimeoutError"],
                        })
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots",
                        lambda **_: _batch(
                            attempted=1, persisted=1,
                            receipts=[{"write_status":"SNAPSHOT_WRITE_SUCCEEDED",
                                       "source_snapshot_id":"mlb-one", "can_execute":False}],
                        ))
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22", requested_timezone="America/Chicago",
        max_candidates=4, include_nfl=True, now=NOW,
    )
    assert result["status"] == "COMPLETED_WITH_SOURCE_BLOCKERS"
    assert result["persisted"] == 1
    assert result["blockers"] == ["NFL_PROP_DISCOVERY_FAILED:TimeoutError"]
    assert result["can_execute"] is False


def test_zero_row_external_failure_remains_data_unobtainable(monkeypatch):
    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch",
                        lambda *_a, **_kw: _batch(status="DATA_UNOBTAINABLE"))
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots",
                        lambda **_kw: _batch())
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22", requested_timezone="America/Chicago",
        max_candidates=4, include_nfl=True, now=NOW,
    )
    assert result["status"] == "DATA_UNOBTAINABLE"
    assert result["attempted"] == 0
    assert result["can_execute"] is False


def test_genuine_write_failure_cannot_be_reclassified_as_model_unavailable(monkeypatch):
    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch",
                        lambda *_a, **_kw: _batch(
                            attempted=1, held=1, excluded=0, write_failed=1,
                            status="RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE",
                        ))
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots",
                        lambda **_kw: _batch())
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22", requested_timezone="America/Chicago",
        max_candidates=4, include_nfl=True, now=NOW,
    )
    assert result["status"] == "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
    assert result["snapshot_write_failed"] == 1
    assert result["can_execute"] is False


def test_refresh_trigger_only_for_selected_stale_captures():
    from datetime import timedelta
    from v17.daily_snapshot_runtime import _prop_manifest_requires_refresh
    fresh = {"captured_at": (NOW - timedelta(minutes=5)).isoformat()}
    old = {"captured_at": (NOW - timedelta(minutes=31)).isoformat()}
    assert _prop_manifest_requires_refresh([old], selected_limit=1, now=NOW)
    assert not _prop_manifest_requires_refresh([fresh], selected_limit=1, now=NOW)
    assert not _prop_manifest_requires_refresh([fresh, old], selected_limit=1, now=NOW)
    assert _prop_manifest_requires_refresh([fresh, old], selected_limit=2, now=NOW)
    assert not _prop_manifest_requires_refresh([old], selected_limit=0, now=NOW)
    assert not _prop_manifest_requires_refresh([], selected_limit=4, now=NOW)
    # Missing capture time remains unverified; it is not a stale *timestamp* trigger.
    assert not _prop_manifest_requires_refresh([{}], selected_limit=1, now=NOW)


def test_nonempty_stale_daily_manifest_requests_new_evidence_and_reports_source_error(monkeypatch):
    from datetime import timedelta
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime

    db = fixtures._DB([
        {**fixtures._snapshot("Existing Stale NFL", index=100),
         "captured_at": (fixtures.NOW - timedelta(hours=2)).isoformat()},
    ])
    calls = []

    def acquire(**kwargs):
        calls.append(kwargs)
        return {
            "status": "COMPLETED_WITH_SOURCE_BLOCKERS",
            "attempted": 0, "persisted": 0,
            "snapshot_write_succeeded": 0, "snapshot_write_failed": 0,
            "explicit_prewrite_exclusions": 0, "receipts": [],
            "blockers": ["NFL_PROP_DISCOVERY_FAILED:TimeoutError"],
            "can_execute": False,
        }

    monkeypatch.setattr(runtime, "acquire_daily_prop_snapshots", acquire)
    # Bypass the globally installed Sep-21 wrapper, which intentionally forces
    # acquisition even for fresh manifests; test the Daily core freshness rule.
    request = runtime.DailySnapshotRequest(
        requested_slate_date=fixtures.SLATE, requested_timezone="America/Chicago",
        lanes=["PROPS"],
    )
    result = runtime._run_daily_snapshot_impl(
        request, db=db, market_api=fixtures._Market(), event_api=object(),
    )
    assert len(calls) == 1
    assert calls[0]["include_nfl"] is True
    assert calls[0]["include_nba"] is True
    assert calls[0]["max_candidates"] >= 1
    assert calls[0]["refresh_targets"][0]["player"] == "Existing Stale NFL"
    assert "NFL_PROP_DISCOVERY_FAILED:TimeoutError" in result["blockers"]
    assert result["rows"][0]["identity"]["sport"] == "NFL"
    assert result["rows"][0]["probability_publishable"] is False
    assert result["can_execute"] is False


def test_nba_only_daily_acquisition_skips_mlb_source_and_keeps_budget(monkeypatch):
    from v17 import nba_prop_auto_hydration as nba_sources

    monkeypatch.setattr(nba_sources, "nba_prop_pregame_sources_ready", lambda: True)
    nba_calls = []
    monkeypatch.setattr(
        daily, "_acquire_nba_daily_prop_snapshots",
        lambda **kwargs: nba_calls.append(kwargs) or _batch(attempted=7, persisted=7),
    )
    monkeypatch.setattr(
        daily, "_acquire_mlb_daily_prop_snapshots",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("MLB_CALLED")),
    )
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22",
        requested_timezone="America/Chicago", max_candidates=21,
        include_nba=True, include_mlb=False, now=NOW,
    )
    assert nba_calls[0]["max_candidates"] == 21
    assert set(result["source_results"]) == {"NBA"}
    assert result["candidate_source"] == "OFFICIAL_NBA_DISCOVERY"
    assert result["attempted"] == result["persisted"] == 7
    assert result["can_execute"] is False


def test_scheduled_internal_daily_nba_acquisition_can_execute_true_is_rejected(monkeypatch):
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime
    from v17.daily_snapshot_oidc_bridge import InternalDailySnapshotRequest
    import pytest

    monkeypatch.setattr(
        runtime,
        "acquire_daily_prop_snapshots",
        lambda **_k: {
            "status": "COMPLETED", "attempted": 1, "hydrated": 1,
            "persisted": 1, "held": 0, "blockers": [], "receipts": [],
            "can_execute": True,
        },
    )
    monkeypatch.setattr(runtime, "_team_rows", lambda *_a, **_k: [])
    monkeypatch.setattr(runtime, "_cross_sport_moneyline_rows", lambda *_a, **_k: None)
    monkeypatch.setattr(runtime, "_run_nba_pra_offer_intake", lambda *_a, **_k: None)
    with pytest.raises(RuntimeError, match="NBA_FORWARD_EVIDENCE_CAN_EXECUTE_INVARIANT_FAILED"):
        runtime._run_daily_snapshot_impl(
            InternalDailySnapshotRequest(
                requested_slate_date=fixtures.SLATE,
                requested_timezone="America/Chicago",
                lanes=["MONEYLINE"], max_props=0, max_team_events=0,
                response_mode="COMPACT", include_nba=True,
            ),
            db=fixtures._DB([]), market_api=fixtures._Market(), event_api=object(),
        )


def test_scheduled_internal_daily_nba_acquisition_reports_source_rights_hold(monkeypatch):
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime
    from v17 import nba_prop_auto_hydration as nba_sources
    from v17.daily_snapshot_oidc_bridge import InternalDailySnapshotRequest

    monkeypatch.setattr(nba_sources, "nba_prop_pregame_sources_ready", lambda: False)
    monkeypatch.setattr(
        daily, "_acquire_mlb_daily_prop_snapshots",
        lambda **_k: (_ for _ in ()).throw(AssertionError("MLB_CALLED")),
    )
    http_calls = []

    def record_http(url, **kwargs):
        http_calls.append(url)
        raise AssertionError("NBA_SOURCE_CALLED_WITHOUT_RIGHTS")

    real_acquire = runtime.acquire_daily_prop_snapshots

    def acquire(**kwargs):
        kwargs["http_get"] = record_http
        kwargs["now"] = NOW
        return real_acquire(**kwargs)

    monkeypatch.setattr(runtime, "acquire_daily_prop_snapshots", acquire)
    monkeypatch.setattr(runtime, "_team_rows", lambda *_a, **_k: [])
    monkeypatch.setattr(runtime, "_cross_sport_moneyline_rows", lambda *_a, **_k: None)
    monkeypatch.setattr(runtime, "_run_nba_pra_offer_intake", lambda *_a, **_k: None)
    result = runtime._run_daily_snapshot_impl(
        InternalDailySnapshotRequest(
            requested_slate_date=fixtures.SLATE,
            requested_timezone="America/Chicago",
            lanes=["MONEYLINE"], max_props=0, max_team_events=0,
            response_mode="COMPACT", include_nba=True,
        ),
        db=fixtures._DB([]), market_api=fixtures._Market(), event_api=object(),
    )
    acquisition = result["nba_forward_acquisition"]
    assert acquisition["status"] == "DATA_UNOBTAINABLE"
    assert acquisition["attempted"] == acquisition["persisted"] == 0
    assert acquisition["blockers"] == ["NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"]
    assert "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING" in result["blockers"]
    assert http_calls == []
    assert result["can_execute"] is False
    assert acquisition["can_execute"] is False


def test_daily_runtime_prop_acquisition_reports_nba_source_rights_hold(monkeypatch):
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime
    from v17 import nba_prop_auto_hydration as nba_sources

    monkeypatch.setattr(nba_sources, "nba_prop_pregame_sources_ready", lambda: False)
    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch", lambda *_a, **_k: _batch())
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots", lambda **_k: _batch())
    http_calls = []

    def record_http(url, **kwargs):
        http_calls.append(url)
        raise AssertionError("NBA_SOURCE_CALLED_WITHOUT_RIGHTS")

    real_acquire = runtime.acquire_daily_prop_snapshots
    seen = {}

    def acquire(**kwargs):
        seen.update(kwargs)
        kwargs["http_get"] = record_http
        kwargs["now"] = NOW
        return real_acquire(**kwargs)

    monkeypatch.setattr(runtime, "acquire_daily_prop_snapshots", acquire)
    result = runtime._run_daily_snapshot_impl(
        runtime.DailySnapshotRequest(
            requested_slate_date=fixtures.SLATE, requested_timezone="America/Chicago",
            lanes=["PROPS"],
        ),
        db=fixtures._DB([]), market_api=fixtures._Market(), event_api=object(),
    )
    assert seen["include_nfl"] is True
    assert seen["include_nba"] is True
    assert "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING" in result["blockers"]
    assert http_calls == []
    assert result["can_execute"] is False


def test_nonempty_fresh_daily_manifest_does_not_repeat_acquisition(monkeypatch):
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime

    db = fixtures._DB([fixtures._snapshot("Current NFL", index=101)])
    monkeypatch.setattr(
        runtime, "acquire_daily_prop_snapshots",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("FRESH_MANIFEST_REACQUIRED")),
    )
    request = runtime.DailySnapshotRequest(
        requested_slate_date=fixtures.SLATE, requested_timezone="America/Chicago",
        lanes=["PROPS"],
    )
    result = runtime._run_daily_snapshot_impl(
        request, db=db, market_api=fixtures._Market(), event_api=object(),
    )
    assert len(result["rows"]) == 1
    assert result["can_execute"] is False


def test_trusted_forced_acquisition_with_fresh_existing_manifest(monkeypatch):
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime
    from v17.sep21_orchestration_integrity_repair import _DAILY_CONTEXT

    db = fixtures._DB([fixtures._snapshot("Already Fresh NFL", index=501)])
    calls = []
    monkeypatch.setattr(
        runtime, "acquire_daily_prop_snapshots",
        lambda **kwargs: calls.append(kwargs) or {
            "status": "COMPLETED", "attempted": 0, "persisted": 0,
            "snapshot_write_succeeded": 0, "snapshot_write_failed": 0,
            "explicit_prewrite_exclusions": 0, "receipts": [],
            "blockers": [], "can_execute": False,
        },
    )
    token = _DAILY_CONTEXT.set({"force_current_acquisition": True})
    try:
        result = runtime._run_daily_snapshot_impl(
            runtime.DailySnapshotRequest(
                requested_slate_date=fixtures.SLATE, requested_timezone="America/Chicago",
                lanes=["PROPS"],
            ),
            db=db, market_api=fixtures._Market(), event_api=object(),
        )
    finally:
        _DAILY_CONTEXT.reset(token)
    assert len(calls) == 1
    assert calls[0]["refresh_targets"] == []
    assert calls[0]["include_nfl"] is True
    assert calls[0]["include_nba"] is True
    assert len(result["rows"]) == 1
    assert result["rows"][0]["identity"]["player"] == "Already Fresh NFL"
    assert result["can_execute"] is False


def test_priority_stale_manifest_identity_routes_to_nfl_source(monkeypatch):
    from v17 import nfl_prop_evidence_control_plane as source
    seen = []

    def acquire(req, **kwargs):
        seen.append(kwargs["priority_targets"])
        return _batch()

    monkeypatch.setattr(source, "acquire_nfl_forward_evidence_batch", acquire)
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots", lambda **kwargs: _batch())
    result = daily.acquire_daily_prop_snapshots(
        db=object(), requested_date="2026-11-22",
        requested_timezone="America/Chicago",
        max_candidates=6, include_nfl=True, now=NOW,
        refresh_targets=[
            {"sport": "NFL", "event_id": "2026_11_DAL_PHI",
             "player": "Exact Stale Player", "stat_type": "RECEIVING_YARDS",
             "line": 65.5},
            {"sport": "MLB", "event_id": "MLB:123", "player": "Other",
             "stat_type": "PITCHER_STRIKEOUTS"},
        ],
    )
    assert seen == [(("2026_11_DAL_PHI", "Exact Stale Player", "RECEIVING_YARDS"),)]
    assert result["can_execute"] is False


def test_nfl_empty_manifest_rotation_advances_between_hourly_runs(monkeypatch):
    """Repeated scheduled research scans must not starve later NFL candidates."""
    seen = []

    def acquire(req, **_kwargs):
        seen.append((req.candidate_offset, req.candidate_rotation))
        return _batch(attempted=2, next_offset=None)

    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch", acquire)
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots", lambda **_: _batch())
    from datetime import timedelta
    for offset in range(3):
        result = daily.acquire_daily_prop_snapshots(
            db=object(), requested_date="2026-11-22",
            requested_timezone="America/Chicago",
            max_candidates=4, include_nfl=True, now=NOW + timedelta(hours=offset),
        )
        assert result["attempted"] == 2
        assert result["can_execute"] is False
    assert [rotation for _, rotation in seen] == [
        int(NOW.timestamp() // 3600) + i for i in range(3)
    ]
    assert all(offset == 0 for offset, _ in seen)


def test_priority_stale_identity_disables_rotation_regardless_of_hour(monkeypatch):
    seen = []

    def acquire(req, **kwargs):
        seen.append((req.candidate_rotation, kwargs["priority_targets"]))
        return _batch()

    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch", acquire)
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots", lambda **_: _batch())
    target = {"sport": "NFL", "event_id": "2026_11_DAL_PHI",
              "player": "Official Stale Player", "stat_type": "RECEIVING_YARDS"}
    for rotation in (0, 1000):
        result = daily.acquire_daily_prop_snapshots(
            db=object(), requested_date="2026-11-22",
            requested_timezone="America/Chicago", max_candidates=4,
            include_nfl=True, now=NOW, nfl_rotation=rotation,
            refresh_targets=[target],
        )
        assert result["can_execute"] is False
    assert seen == [(None, (("2026_11_DAL_PHI", "Official Stale Player", "RECEIVING_YARDS"),))] * 2


def test_negative_rotation_is_rejected_without_source_calls(monkeypatch):
    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch",
                        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("SOURCE_CALLED")))
    monkeypatch.setattr(daily, "_acquire_mlb_daily_prop_snapshots",
                        lambda **_k: (_ for _ in ()).throw(AssertionError("SOURCE_CALLED")))
    import pytest
    with pytest.raises(ValueError, match="NFL_PROP_ROTATION_INVALID"):
        daily.acquire_daily_prop_snapshots(
            db=object(), requested_date="2026-11-22",
            requested_timezone="America/Chicago", max_candidates=4,
            include_nfl=True, now=NOW, nfl_rotation=-1,
        )


def test_discovery_line_fitted_probability_never_becomes_verified_market_card():
    """A successful sporting model is not a quote, edge or card permission."""
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime

    snapshot = fixtures._snapshot("Synthetic Research NFL", index=601)
    snapshot["source_timestamps"] = {
        "WOW_AUTONOMOUS_DISCOVERY_LINE": NOW.isoformat(),
    }
    db = fixtures._DB([snapshot])
    result = runtime._run_daily_snapshot_impl(
        runtime.DailySnapshotRequest(
            requested_slate_date=fixtures.SLATE,
            requested_timezone="America/Chicago", lanes=["PROPS"], response_mode="FULL",
        ),
        db=db, market_api=fixtures._Market(publishable={"Synthetic Research NFL"}),
        event_api=object(),
    )
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert row["row_status"] == "COMPLETED"  # sporting model remains evaluated
    assert row["result"]["probability_publishable"] is True
    assert row["market_offer_verification"]["status"] == "MARKET_OFFER_NOT_ATTESTED"
    assert row["market_offer_verification"]["exact_offer_verified"] is False
    assert row["market_offer_verification"]["line_provenance"] == (
        "AUTONOMOUS_DISCOVERY_PRIOR10_HALF_POINT"
    )
    assert row["market_card_eligible"] is False
    assert row["result"]["market_value_edge_eligible"] is False
    assert result["can_execute"] is False


def test_legacy_unproven_offer_also_cannot_authorize_a_card():
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime

    row = fixtures._snapshot("Unproven Offer Player", index=602)
    result = runtime._run_daily_snapshot_impl(
        runtime.DailySnapshotRequest(
            requested_slate_date=fixtures.SLATE,
            requested_timezone="America/Chicago", lanes=["PROPS"], response_mode="FULL",
        ),
        db=fixtures._DB([row]),
        market_api=fixtures._Market(publishable={"Unproven Offer Player"}),
        event_api=object(),
    )
    assert result["rows"][0]["market_offer_verification"]["line_provenance"] == (
        "UNVERIFIED_SOURCE_LINE"
    )
    assert result["rows"][0]["market_card_eligible"] is False
    assert result["rows"][0]["result"]["probability_publishable"] is True
    assert result["can_execute"] is False


def test_compact_acquisition_bounds_nba_readback_and_route_counts():
    from v17.daily_response_contract import compact_acquisition

    route_counts = {
        f"ROUTE_{index}": {
            "attempted": index + 1,
            "persisted": index,
            "readback_verified": index,
            "extra": "drop",
        }
        for index in range(20)
    }
    compact = compact_acquisition({
        "status": "COMPLETED_WITH_SOURCE_BLOCKERS",
        "attempted": 7,
        "persisted": 2,
        "held": 5,
        "receipts": [],
        "blockers": ["NBA_DAILY_CANONICAL_READBACK_MISMATCH"],
        "slate_dates": ["2026-11-22", "2026-11-23", "2026-11-24"],
        "slate_counts": {
            "2026-11-22": {
                "attempted": 4, "persisted": 2, "readback_verified": 1, "extra": "drop",
            },
            "2026-11-23": {
                "attempted": 4, "persisted": 2, "readback_verified": 1,
            },
            "2026-11-24": {
                "attempted": 1, "persisted": 0, "readback_verified": 0,
            },
        },
        "route_counts": route_counts,
        "canonical_readback": {
            "status": "MISMATCH",
            "scope": "RECEIPT_SNAPSHOT_IDS_ONLY",
            "expected_rows": 100,
            "verified_rows": 0,
            "missing_count": 100,
            "missing_snapshot_ids": [f"missing-{index}" for index in range(100)],
            "routes_expected": 7,
            "routes_persisted": 7,
            "routes_readback_verified": 0,
            "all_seven_routes_persisted": False,
            "balanced": False,
            "can_execute": True,
            "extra": "drop",
        },
        "can_execute": False,
    })
    assert len(compact["route_counts"]) == 7
    assert all(
        set(counts) == {"attempted", "persisted", "readback_verified"}
        for counts in compact["route_counts"].values()
    )
    assert compact["slate_dates"] == ["2026-11-22", "2026-11-23"]
    assert set(compact["slate_counts"]) == {"2026-11-22", "2026-11-23"}
    assert compact["slate_counts"]["2026-11-22"] == {
        "attempted": 4, "persisted": 2, "readback_verified": 1,
    }
    readback = compact["canonical_readback"]
    assert readback["status"] == "MISMATCH"
    assert readback["missing_count"] == 100
    assert len(readback["missing_snapshot_ids"]) == 50
    assert readback["missing_snapshot_ids_count"] == 100
    assert readback["missing_snapshot_ids_truncated"] == 50
    assert readback["all_seven_routes_persisted"] is False
    assert readback["balanced"] is False
    assert readback["can_execute"] is False
    assert "extra" not in readback
    assert compact["can_execute"] is False


def test_compact_mode_preserves_unquoted_market_no_card_ceiling():
    from v17 import test_active_season_phase_a_daily_chain as fixtures
    from v17 import daily_snapshot_runtime as runtime
    record = fixtures._snapshot("Compact Synthetic Prop", index=603)
    record["source_timestamps"] = {"WOW_AUTONOMOUS_DISCOVERY_LINE": NOW.isoformat()}
    report = runtime._run_daily_snapshot_impl(
        runtime.DailySnapshotRequest(
            requested_slate_date=fixtures.SLATE,
            requested_timezone="America/Chicago", lanes=["PROPS"],
            response_mode="COMPACT",
        ),
        db=fixtures._DB([record]),
        market_api=fixtures._Market(publishable={"Compact Synthetic Prop"}),
        event_api=object(),
    )
    assert report["response_mode"] == "COMPACT"
    row = report["rows"][0]
    assert row["probability_publishable"] is True
    assert row["market_offer_verification"]["status"] == "MARKET_OFFER_NOT_ATTESTED"
    assert row["market_offer_verification"]["exact_offer_verified"] is False
    assert row["market_card_eligible"] is False
    assert row["market_value_edge_eligible"] is False
    assert "result" not in row  # full scoring evidence remains in detail retrieval
    assert report["can_execute"] is False
