"""Scoped canonical prop batches preserve native scoring and fail closed on drift."""
from copy import deepcopy
import hashlib
import json
import pytest
from pydantic import ValidationError
from v17 import daily_snapshot_runtime as daily
from v17 import daily_async_runtime as async_daily

BASE = {"requested_slate_date": "2099-01-01", "requested_timezone": "UTC",
        "lanes": ["PROPS"], "max_props": 12, "response_mode": "FULL"}

def manifest():
    return [{"sport": sport, "source_snapshot_id": f"{sport}-{i:02}",
             "event_id": f"{sport}-event-{i}", "player": f"Player {i}",
             "stat_type": "POINTS", "line": 10.5, "event_start_time": "2099-01-01T20:00:00Z"}
            for sport, n in (("NFL", 12), ("NBA", 15)) for i in range(n)]

class Market:
    def __init__(self):
        self.calls = []
    @staticmethod
    def ScorePropRequest(**kwargs):
        return kwargs
    def score_prop(self, req, _identity):
        self.calls.append(req)
        return {"code": "MODEL_INPUTS_INSUFFICIENT", "can_execute": False}

def run(monkeypatch, rows, scope, market=None, *, read_complete=True, mode="FULL"):
    def read(*args, stats, **kwargs):
        stats.update(read_complete=read_complete, raw_rows_read=len(rows), canonical_merged_rows=0)
        return deepcopy(rows)
    monkeypatch.setattr(daily, "_prop_manifest_rows", read)
    monkeypatch.setattr(daily, "_run_nba_pra_offer_intake", lambda *a: pytest.fail("unexpected intake"))
    monkeypatch.setattr(daily, "acquire_daily_prop_snapshots", lambda **k: pytest.fail("unexpected acquisition"))
    monkeypatch.setattr(daily, "persist_row_detail", lambda db, run_id, rows, request_context:
                        {"detail_available": bool(rows), "rows_persisted": len(rows), "blockers": []})
    market = market or Market()
    result = daily._run_daily_snapshot_impl(daily.DailySnapshotRequest(**{**BASE, "response_mode": mode}, prop_scope=scope),
                                           db=object(), market_api=market, event_api=object())
    return result, market

def test_nba_pages_are_bounded_and_never_score_nfl(monkeypatch):
    rows = manifest()
    one, market = run(monkeypatch, rows, {"sport": "NBA"})
    receipt = one["prop_scope_receipt"]
    assert receipt["status"] == "PAGE_RECONCILED"
    assert receipt["next_offset"] == 12
    assert receipt["scope_eligible_rows"] == 15
    assert len(market.calls) == 24
    assert {r["sport"] for r in market.calls} == {"NBA"}
    assert one["prop_candidate_accounting"]["balanced"] is True
    two, market2 = run(monkeypatch, list(reversed(rows)), {"sport": "NBA", "offset": 12,
                                 "manifest_hash": receipt["manifest_hash"]})
    assert two["prop_scope_receipt"]["status"] == "PAGE_RECONCILED"
    assert two["prop_scope_receipt"]["next_offset"] is None
    assert len(market2.calls) == 6
    ids1 = {r["identity"]["source_snapshot_id"] for r in one["rows"]}
    ids2 = {r["identity"]["source_snapshot_id"] for r in two["rows"]}
    assert not ids1 & ids2
    assert len(ids1 | ids2) == 15
    assert two["prop_scope_receipt"]["full_board_claim_allowed"] is False

def test_changed_manifest_blocks_before_scoring(monkeypatch):
    rows = manifest()
    one, _ = run(monkeypatch, rows, {"sport": "NBA"})
    rows[-1]["source_snapshot_id"] = "changed"
    two, market = run(monkeypatch, rows, {"sport": "NBA", "offset": 12,
                          "manifest_hash": one["prop_scope_receipt"]["manifest_hash"]})
    assert two["prop_scope_receipt"]["status"] == "SCOPE_MANIFEST_DRIFT"
    assert "SCOPE_MANIFEST_DRIFT" in two["blockers"]
    assert not market.calls and not two["rows"]

@pytest.mark.parametrize("scope", [{"sport": "INVALID"}, {"sport": "NBA", "offset": 1},
                                  {"sport": "NBA", "offset": -1}])
def test_both_request_models_reject_invalid_scope(scope):
    for model in (daily.DailySnapshotRequest, async_daily.AsyncDailySubmitRequest):
        with pytest.raises(ValidationError):
            model(**BASE, prop_scope=scope)

def test_empty_scope_is_not_complete_discovery(monkeypatch):
    result, market = run(monkeypatch, manifest(), {"sport": "WNBA"})
    assert result["prop_scope_receipt"]["status"] == "NO_CANONICAL_SCOPE_ROWS"
    assert not market.calls
    assert result["prop_scope_receipt"]["full_board_claim_allowed"] is False

@pytest.mark.parametrize("overrides", [{"lanes": ["PROPS", "MONEYLINE"]}, {"max_props": 0}])
def test_scope_rejects_mixed_lanes_and_zero_limit(overrides):
    for model in (daily.DailySnapshotRequest, async_daily.AsyncDailySubmitRequest):
        with pytest.raises(ValidationError):
            model(**{**BASE, **overrides}, prop_scope={"sport": "NBA"})

def test_async_idempotency_payload_legacy_hash_and_scope_binding():
    class DB:
        def table(self, name):
            return self
        def insert(self, payload):
            self.payload = payload
            return self
        def execute(self):
            return type("Result", (), {"data": []})()
    db = DB()
    legacy = async_daily.AsyncDailySubmitRequest(**BASE)
    async_daily._submit(db, legacy)
    unscoped = db.payload.copy()
    # Exact pre-change payload and hash, including defaults.
    expected = {**BASE, "max_team_events": 6}
    assert unscoped["request_payload"] == expected
    expected_hash = hashlib.sha256(json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert unscoped["request_hash"] == expected_hash
    scoped = async_daily.AsyncDailySubmitRequest(**BASE, prop_scope={"sport": "NBA"})
    async_daily._submit(db, scoped)
    assert db.payload["request_hash"] != expected_hash
    restored = daily.DailySnapshotRequest(**db.payload["request_payload"])
    assert restored.prop_scope.sport == "NBA"

def test_detail_persistence_failure_disables_continuation(monkeypatch):
    rows = manifest()
    original = daily._run_daily_snapshot_impl
    def fail_detail(req, **kwargs):
        monkeypatch.setattr(daily, "persist_row_detail", lambda *a, **k:
                            {"detail_available": False, "rows_persisted": 0,
                             "blockers": ["DETAIL_PERSISTENCE_FAILED"]})
        return original(req, **kwargs)
    monkeypatch.setattr(daily, "_run_daily_snapshot_impl", fail_detail)
    result, _ = run(monkeypatch, rows, {"sport": "NBA"})
    assert result["prop_scope_receipt"]["status"] == "SCOPE_PAGE_RECONCILIATION_FAILED"
    assert result["prop_scope_receipt"]["next_offset"] is None
    assert result["prop_scope_receipt"]["page_reconciled"] is False

def test_scoped_wrapper_does_not_require_or_force_acquisition(monkeypatch):
    from v17 import sep21_orchestration_integrity_repair as repair
    original = daily.run_daily_snapshot
    original_manifest = daily._prop_manifest_rows
    original_acquire = daily.acquire_daily_prop_snapshots
    original_classify = daily.classify_stage_status
    monkeypatch.setattr(daily, "_v17_sep21_current_acquisition_repair_installed", False, raising=False)
    def wrapped(req, **kwargs):
        assert not repair.force_daily_prop_acquisition()
        return {"can_execute": False}
    monkeypatch.setattr(daily, "run_daily_snapshot", wrapped)
    try:
        assert repair.install_daily_current_acquisition_repair()
        result = daily.run_daily_snapshot(daily.DailySnapshotRequest(**BASE, prop_scope={"sport": "NBA"}),
                                          db=object(), market_api=object(), event_api=object())
        assert result["current_acquisition_required"] is False
        assert result["current_acquisition_attempted"] is False
    finally:
        daily.run_daily_snapshot = original
        daily._prop_manifest_rows = original_manifest
        daily.acquire_daily_prop_snapshots = original_acquire
        daily.classify_stage_status = original_classify


def test_incomplete_read_does_not_score_and_compact_preserves_receipt(monkeypatch):
    result, market = run(monkeypatch, manifest(), {"sport": "NBA"},
                         read_complete=False, mode="COMPACT")
    assert result["prop_scope_receipt"]["status"] == "SCOPE_MANIFEST_READ_INCOMPLETE"
    assert result["prop_scope_receipt"]["manifest_hash"] is None
    assert not market.calls
    assert result["response_mode"] == "COMPACT"
    result, _ = run(monkeypatch, manifest(), {"sport": "NBA"}, mode="COMPACT")
    assert result["prop_scope_receipt"]["status"] == "PAGE_RECONCILED"
    assert result["prop_scope_receipt"]["selected_rows"] == 12


@pytest.mark.parametrize("lanes,max_props", [(["MONEYLINE"], 0), (["PROPS"], 0), (["PROPS"], 1)])
def test_legacy_internal_contract_without_scope_remains_accepted(monkeypatch, lanes, max_props):
    from v17.daily_snapshot_oidc_bridge import InternalDailySnapshotRequest
    legacy_rows = manifest()[:1]
    def read(*args, stats, **kwargs):
        stats.update(read_complete=True, raw_rows_read=len(legacy_rows), canonical_merged_rows=0)
        return deepcopy(legacy_rows)
    monkeypatch.setattr(daily, "_prop_manifest_rows", read)
    monkeypatch.setattr(daily, "force_daily_prop_acquisition", lambda: False)
    monkeypatch.setattr(daily, "acquire_daily_prop_snapshots", lambda **k: pytest.fail("unexpected acquisition"))
    monkeypatch.setattr(daily, "_team_rows", lambda *a: [])
    monkeypatch.setattr(daily, "_cross_sport_moneyline_rows", lambda *a, **k: None)
    monkeypatch.setattr(daily, "persist_row_detail", lambda db, run_id, rows, request_context:
                        {"detail_available": bool(rows), "rows_persisted": len(rows), "blockers": []})
    intake_calls = []
    monkeypatch.setattr(daily, "_run_nba_pra_offer_intake", lambda *a: intake_calls.append(a))
    db, market = object(), Market()
    result = daily._run_daily_snapshot_impl(
        InternalDailySnapshotRequest(**{**BASE, "lanes": lanes, "max_props": max_props}),
        db=db, market_api=market, event_api=object(),
    )
    assert result["can_execute"] is False
    assert "prop_scope_receipt" not in result
    assert intake_calls == [(db, market)]
