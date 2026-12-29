"""A receipt lookup with a request_id answers for that request (#718)."""
from __future__ import annotations

import pytest

from v17 import nfl_prop_boundary_integrity as boundary
from v17 import prediction_receipt_lookup_runtime as runtime
from v17.test_prediction_receipt_durable_fallback import _Db

EVENT, PLAYER = "2026_16_GB_CHI", "Caleb Williams"
REQUEST = "wow718-18cc5523-20261225-B"
SNAPSHOT = "176e4786-6044-5132-850a-a77c20f09fe9"
OURS = {"MORE": "965fb1df-cbbd-5602-87d5-eb181029d3ae", "LESS": "8a88197a-ad84-5602-b8c4-bfb7a282252f"}
IDENTITY = {"event_id": EVENT, "sport": "NFL", "player": PLAYER, "stat_type": "PASSING_YARDS", "line": 263.5}


def _prediction(pid, direction, hour, **overrides):
    stamp = f"2026-12-24T{hour:02d}:00:00+00:00"
    return {**IDENTITY, "source_snapshot_id": SNAPSHOT, "prediction_id": pid, "direction": direction, "created_at": stamp, "locked_at": stamp,
            "model_timestamp": stamp, "event_start_time": "2026-12-25T18:00:00+00:00",
            "calibrated_probability": 0.5, "calibrated_probability_lower_bound": 0.45, **overrides}


def _state(direction, *, key=None, request_id=REQUEST, **overrides):
    return {"run_id": runtime._run_id(request_id), "row_key": key or f"caleb-2635-{direction.lower()}",
            "event_id": EVENT, "event_start_time": "2026-12-25T18:00:00+00:00", "sport": "NFL",
            "player": PLAYER, "stat_type": "PASSING_YARDS", "exact_line": 263.5, "direction": direction,
            "terminal_status": "REJECTED", "terminal_code": "NO_LOW_PROBABILITY", "model_evaluated": True,
            "prediction_id": OURS[direction], "source_snapshot_id": SNAPSHOT, "can_execute": False, **overrides}


def _history():
    """Three older predictions per side, plus the pair this request produced."""
    rows = [_prediction(f"{d}-old-{h}", d, h) for d in OURS for h in (1, 2, 3)]
    return rows + [_prediction(OURS[d], d, 5) for d in OURS]


@pytest.fixture(params=["base", "production_wrapper"])
def lookup(request, monkeypatch):
    base = boundary._ORIGINAL_RECEIPT_LOOKUP
    monkeypatch.setattr(runtime, "lookup_prediction_receipts", base)
    if request.param == "production_wrapper":
        monkeypatch.setattr(runtime, "_wow_no_prediction_receipt_semantics", False, raising=False)
        boundary._install_receipt_semantics()

    def run(db, *rows, request_id=REQUEST):
        batch = runtime.PredictionReceiptLookupBatch.model_validate({"request_id": request_id, "rows": list(rows)})
        result = runtime.lookup_prediction_receipts(db, batch)
        assert result["reconciliation_pass"] is True and result["can_execute"] is False
        return result["rows"]

    return run


def _asked(direction, **extra):
    return {**IDENTITY, "direction": direction, **extra}


@pytest.mark.parametrize("keyed", [True, False])
def test_request_id_selects_its_own_prediction_from_history(lookup, keyed):
    db = _Db(_history(), [_state("MORE"), _state("LESS")])
    keys = {d: {"row_key": f"caleb-2635-{d.lower()}"} if keyed else {} for d in OURS}

    rows = lookup(db, *(_asked(d, **keys[d]) for d in OURS))

    for direction, row in zip(OURS, rows):
        assert (row["status"], row["match_count"]) == ("MATCHED", 1)
        assert row["code"] == "IMMUTABLE_PREGAME_PREDICTION_MATCHED"
        assert row["matches"][0]["governed_prediction_id"] == OURS[direction]
        assert row["receipt_scope"] == "REQUEST"
        assert row["ledger_row_key"] == f"caleb-2635-{direction.lower()}"


def test_default_keys_in_another_order_still_resolve_by_identity(lookup):
    db = _Db(_history(), [_state("MORE", key="row-1"), _state("LESS", key="row-2")])
    (row,) = lookup(db, _asked("LESS"))
    assert row["matches"][0]["governed_prediction_id"] == OURS["LESS"]
    assert row["ledger_row_key"] == "row-2"


def test_explicit_key_for_the_other_side_is_blocked(lookup):
    db = _Db(_history(), [_state("MORE"), _state("LESS")])
    (row,) = lookup(db, _asked("LESS", row_key="caleb-2635-more"))
    assert (row["status"], row["code"]) == ("BLOCKED", "DURABLE_ROW_IDENTITY_CONFLICT")
    assert row["matches"] == []


def test_without_request_id_history_stays_ambiguous(lookup):
    (row,) = lookup(_Db(_history(), [_state("MORE")]), _asked("MORE"), request_id=None)
    assert row["code"] == "MULTIPLE_PREDICTION_RECEIPTS_MATCH"


def test_unknown_request_never_claims_request_scope(lookup):
    db = _Db([_prediction("only-one", "MORE", 1)], [_state("MORE")])
    (row,) = lookup(db, _asked("MORE"), request_id="some-other-request")
    assert row["status"] == "MATCHED" and row["receipt_scope"] == "IDENTITY"


def test_row_held_before_scoring_does_not_borrow_an_older_prediction(lookup):
    held = _state("MORE", terminal_status="HELD", terminal_code="RUN_INVALID_ACQUISITION_INCOMPLETE",
                  model_evaluated=False, prediction_id=None)
    (row,) = lookup(_Db([_prediction("only-one", "MORE", 1)], [held]), _asked("MORE"))
    assert row["status"] == "DURABLE_TERMINAL" and row["matches"] == []


def test_ledger_prediction_missing_or_different_is_blocked(lookup):
    missing = [p for p in _history() if p["prediction_id"] != OURS["MORE"]]
    (row,) = lookup(_Db(missing, [_state("MORE")]), _asked("MORE"))
    assert (row["status"], row["code"]) == ("BLOCKED", "PREDICTION_RECEIPT_INTEGRITY_MISMATCH")

    altered = [*missing, _prediction(OURS["MORE"], "MORE", 5, line=250.5)]
    (row,) = lookup(_Db(altered, [_state("MORE")]), _asked("MORE"))
    assert (row["status"], row["code"]) == ("BLOCKED", "PREDICTION_RECEIPT_IDENTITY_CONFLICT")


def test_two_ledger_rows_with_different_predictions_are_not_guessed(lookup):
    db = _Db(_history(), [_state("MORE"), _state("MORE", key="again", prediction_id="MORE-old-1")])
    (row,) = lookup(db, _asked("MORE"))
    assert (row["status"], row["code"]) == ("BLOCKED", "DURABLE_ROW_STATE_AMBIGUOUS")


def test_pending_row_keeps_the_existing_recovery_path(lookup):
    pending = _state("MORE", terminal_status="PENDING", model_evaluated=False, prediction_id=None)
    ask = _asked("MORE", row_key="caleb-2635-more")
    (row,) = lookup(_Db([], [pending]), ask)
    assert row["code"] == "DURABLE_ROW_PENDING_SAFE_TO_RESUME"
    (row,) = lookup(_Db([_prediction("written-before-crash", "MORE", 1)], [pending]), ask)
    assert row["matches"][0]["governed_prediction_id"] == "written-before-crash"


def test_unreadable_ledger_falls_back_without_claiming_request_scope(lookup):
    class _NoLedger(_Db):
        def table(self, name):
            if name == "wow_pick_request_row_states":
                raise RuntimeError("ledger unavailable")
            return super().table(name)

    (row,) = lookup(_NoLedger([_prediction("only-one", "MORE", 1)]), _asked("MORE"))
    assert row["status"] == "MATCHED" and row["receipt_scope"] == "IDENTITY"
    (row,) = lookup(_NoLedger(_history()), _asked("MORE"))
    assert row["code"] == "MULTIPLE_PREDICTION_RECEIPTS_MATCH"


def test_explicit_positional_key_remains_exact(lookup):
    db = _Db(_history(), [_state("MORE", key="row-1"), _state("LESS", key="row-2")])
    (row,) = lookup(db, _asked("LESS", row_key="row-1"))
    assert row["status"] == "BLOCKED"
    assert row["code"] == "DURABLE_ROW_IDENTITY_CONFLICT"
    assert row["matches"] == []


@pytest.mark.parametrize("change", [
    {"source_snapshot_id": "00000000-0000-5000-8000-000000000001"},
    {"source_snapshot_id": None},
    {"event_start_time": "2026-12-25T19:00:00+00:00"},
])
def test_request_scope_requires_durable_source_and_start_binding(lookup, change):
    db = _Db(_history(), [_state("MORE", **change)])
    (row,) = lookup(db, _asked("MORE"))
    assert row["status"] == "BLOCKED"
    assert row["code"] == "PREDICTION_RECEIPT_IDENTITY_CONFLICT"
    assert row["matches"] == []


def test_same_prediction_with_conflicting_durable_source_stays_held(lookup):
    db = _Db(_history(), [_state("MORE"), _state("MORE", key="again", source_snapshot_id="other")])
    (row,) = lookup(db, _asked("MORE"))
    assert row["status"] == "BLOCKED"
    assert row["code"] == "PREDICTION_RECEIPT_IDENTITY_CONFLICT"
    assert row["matches"] == []
