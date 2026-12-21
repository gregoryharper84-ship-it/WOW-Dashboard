"""Fail-closed integrity gates for WOW-first PropsMadness research.

This module validates market freshness, material player-status changes,
sport-scope reconciliation, optimizer dependence receipts, market CLV and
time-separated evaluation. It does not generate probabilities or slips.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping

CAN_EXECUTE = False
EXECUTION_RULE = "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS"
V17_TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
OFFER_MAX_AGE_SECONDS = 120
STATUS_MAX_AGE_SECONDS = 900

_OFFER_IDENTITY_FIELDS = (
    "player_id", "event_id", "market", "period", "line",
    "direction", "platform", "settlement_rule",
)


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _age_seconds(observed_at: Any, as_of: Any) -> float | None:
    observed, current = _instant(observed_at), _instant(as_of)
    if observed is None or current is None:
        return None
    return (current - observed).total_seconds()


def _same_identity(left: Any, right: Any) -> bool:
    if isinstance(left, (int, float, Decimal)) and not isinstance(left, bool):
        try:
            a, b = Decimal(str(left)), Decimal(str(right))
            return a.is_finite() and b.is_finite() and a == b
        except (InvalidOperation, TypeError, ValueError):
            return False
    a, b = str(left or "").strip().casefold(), str(right or "").strip().casefold()
    return bool(a and b and a == b)


def validate_exact_offer(
    candidate: Mapping[str, Any],
    offer: Mapping[str, Any],
    as_of: str,
    *,
    max_age_seconds: int = OFFER_MAX_AGE_SECONDS,
) -> dict[str, Any]:
    """Verify exact offer identity, availability, chart evidence and freshness."""
    reasons: list[str] = []
    for field in _OFFER_IDENTITY_FIELDS:
        expected, actual = candidate.get(field), offer.get(field)
        if field == "line":
            try:
                expected_valid = isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool) and Decimal(str(expected)).is_finite()
                actual_valid = isinstance(actual, (int, float, Decimal)) and not isinstance(actual, bool) and Decimal(str(actual)).is_finite()
            except (InvalidOperation, TypeError, ValueError):
                expected_valid = actual_valid = False
        else:
            expected_valid = isinstance(expected, str) and bool(expected.strip())
            actual_valid = isinstance(actual, str) and bool(actual.strip())
        if not expected_valid:
            reasons.append(f"CANDIDATE_{field.upper()}_MISSING")
        elif not actual_valid:
            reasons.append(f"OFFER_{field.upper()}_MISSING")
        elif not _same_identity(expected, actual):
            reasons.append(f"{field.upper()}_MISMATCH")

    if str(offer.get("status") or "").strip().upper() != "AVAILABLE":
        reasons.append("OFFER_NOT_AVAILABLE")

    age = _age_seconds(offer.get("observed_at"), as_of)
    if age is None:
        reasons.append("OFFER_TIMESTAMP_INVALID")
    elif age < 0:
        reasons.append("OFFER_TIMESTAMP_IN_FUTURE")
    elif age > max_age_seconds:
        reasons.append("OFFER_STALE")

    if offer.get("chart_verified") is not True:
        reasons.append("CHART_NOT_VERIFIED")

    return {
        "state": "VERIFIED" if not reasons else "HELD",
        "reasons": reasons,
        "observed_age_seconds": age,
        "max_age_seconds": max_age_seconds,
        "identity_fields_checked": list(_OFFER_IDENTITY_FIELDS),
        "can_execute": False,
        "terminal_authority": V17_TERMINAL_AUTHORITY,
    }


def classify_material_status_change(
    previous: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
    as_of: str,
    *,
    max_age_seconds: int = STATUS_MAX_AGE_SECONDS,
) -> dict[str, Any]:
    """Force revalidation when trusted availability/role evidence changes."""
    if not isinstance(previous, Mapping) or not isinstance(current, Mapping):
        return {"state": "HELD", "reasons": ["STATUS_SNAPSHOT_MISSING"], "can_execute": False}

    reasons: list[str] = []
    source = str(current.get("status_source") or "").strip()
    if not source or source.casefold() in {"unknown", "unverified", "manual_guess"} or current.get("source_verified") is not True:
        reasons.append("STATUS_SOURCE_UNTRUSTED")
    if str(previous.get("status_source") or "").strip().casefold() != source.casefold():
        reasons.append("STATUS_SOURCE_CHANGED")
    for identity_field in ("athlete_id", "event_id"):
        if not str(previous.get(identity_field) or "").strip() or previous.get(identity_field) != current.get(identity_field):
            reasons.append(f"{identity_field.upper()}_MISMATCH")

    age = _age_seconds(current.get("observed_at"), as_of)
    if age is None:
        reasons.append("STATUS_TIMESTAMP_INVALID")
    elif age < 0:
        reasons.append("STATUS_TIMESTAMP_IN_FUTURE")
    elif age > max_age_seconds:
        reasons.append("STATUS_EVIDENCE_STALE")

    fields = ("availability", "lineup_status", "minutes_role", "role", "expected_minutes_band")
    for field in fields:
        before_present = field in previous and previous.get(field) is not None
        after_present = field in current and current.get(field) is not None
        if not before_present or not after_present:
            reasons.append(f"{field.upper()}_MISSING")
        elif previous.get(field) != current.get(field):
            reasons.append(f"{field.upper()}_CHANGED")

    if reasons and any(reason.endswith("_CHANGED") for reason in reasons):
        state = "REVALIDATE"
    elif reasons:
        state = "HELD"
    else:
        state = "CURRENT"
    return {
        "state": state,
        "reasons": reasons,
        "observed_age_seconds": age,
        "max_age_seconds": max_age_seconds,
        "changed_fields": [r.removesuffix("_CHANGED").lower() for r in reasons if r.endswith("_CHANGED")],
        "can_execute": False,
    }


def reconcile_sport_coverage(
    requested_sports: Iterable[str],
    coverage: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Require terminal, balanced accounting for every explicitly requested sport."""
    requested = list(dict.fromkeys(str(s).strip().upper() for s in requested_sports if str(s).strip()))
    sports: dict[str, Any] = {}
    reasons: list[str] = []
    for sport in requested:
        row = coverage.get(sport) or coverage.get(sport.lower())
        if not isinstance(row, Mapping):
            reasons.append(f"{sport}:COVERAGE_MISSING")
            continue
        required_counts = ("eligible", "scored", "unscored")
        optional_counts = ("held", "rejected")
        if any(key not in row for key in required_counts):
            reasons.append(f"{sport}:COUNTS_MISSING")
            continue
        raw_counts = {key: row.get(key) for key in (*required_counts, *optional_counts)}
        if any(value is not None and (type(value) is not int or value < 0) for value in raw_counts.values()):
            reasons.append(f"{sport}:COUNTS_INVALID")
            continue
        eligible, scored, unscored = (raw_counts[key] for key in required_counts)
        held, rejected = (raw_counts[key] if raw_counts[key] is not None else 0 for key in optional_counts)
        if min(eligible, scored, unscored, held, rejected) < 0:
            reasons.append(f"{sport}:NEGATIVE_COUNT")
        if eligible != scored + unscored:
            reasons.append(f"{sport}:ELIGIBLE_NOT_RECONCILED")
        if row.get("terminal") is not True:
            reasons.append(f"{sport}:NOT_TERMINAL")
        sports[sport] = {
            "eligible": eligible, "scored": scored, "unscored": unscored,
            "held": held, "rejected": rejected, "terminal": row.get("terminal") is True,
        }
    return {
        "state": "COMPLETE" if requested and not reasons else "HELD",
        "requested_sports": requested,
        "sports": sports,
        "reasons": reasons,
        "full_requested_scope_reconciled": bool(requested) and not reasons,
        "can_execute": False,
    }


def validate_optimizer_dependence(receipt: Mapping[str, Any] | None) -> dict[str, Any]:
    """Accept only an explicit optimizer-issued resolved dependence receipt."""
    if not isinstance(receipt, Mapping):
        return {"state": "HELD", "reasons": ["OPTIMIZER_RECEIPT_MISSING"], "can_execute": False}
    reasons: list[str] = []
    if receipt.get("optimizer_approved") is not True:
        reasons.append("OPTIMIZER_NOT_APPROVED")
    if str(receipt.get("dependence_status") or "").upper() != "RESOLVED":
        reasons.append("DEPENDENCE_NOT_RESOLVED")
    if not str(receipt.get("dependence_method") or "").strip():
        reasons.append("DEPENDENCE_METHOD_MISSING")
    if not str(receipt.get("optimizer_receipt_id") or "").strip():
        reasons.append("OPTIMIZER_RECEIPT_ID_MISSING")
    return {
        "state": "PASS" if not reasons else "HELD",
        "reasons": reasons,
        "optimizer_receipt_id": receipt.get("optimizer_receipt_id"),
        "can_execute": False,
    }


def _no_vig_over(decimal_over: Any, decimal_under: Any) -> Decimal | None:
    try:
        over = Decimal(str(decimal_over))
        under = Decimal(str(decimal_under))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not over.is_finite() or not under.is_finite() or over <= 1 or under <= 1:
        return None
    p_over, p_under = Decimal(1) / over, Decimal(1) / under
    total = p_over + p_under
    if total <= 0:
        return None
    return p_over / total


def calculate_no_vig_clv(
    *,
    entry_decimal_over: Any,
    entry_decimal_under: Any,
    close_decimal_over: Any,
    close_decimal_under: Any,
    selected_side: str,
    identity_match: bool = True,
) -> dict[str, Any]:
    """Calculate directional no-vig close-minus-entry probability movement."""
    side = str(selected_side or "").strip().upper()
    if not identity_match or side not in {"OVER", "UNDER"}:
        return {"state": "HELD", "reasons": ["MARKET_IDENTITY_OR_SIDE_INVALID"], "can_execute": False}
    entry_over = _no_vig_over(entry_decimal_over, entry_decimal_under)
    close_over = _no_vig_over(close_decimal_over, close_decimal_under)
    if entry_over is None or close_over is None:
        return {"state": "HELD", "reasons": ["MATCHED_TWO_SIDED_PRICES_REQUIRED"], "can_execute": False}
    entry = entry_over if side == "OVER" else Decimal(1) - entry_over
    close = close_over if side == "OVER" else Decimal(1) - close_over
    delta = close - entry
    return {
        "state": "CALCULATED",
        "method": "PROPORTIONAL_TWO_SIDED_NO_VIG_CLOSE_MINUS_ENTRY",
        "entry_no_vig_probability": float(entry),
        "close_no_vig_probability": float(close),
        "clv_probability_points": float(delta * Decimal(100)),
        "selected_side": side,
        "can_execute": False,
    }


def validate_temporal_holdout(
    *,
    train_rows: Iterable[Mapping[str, Any]],
    test_rows: Iterable[Mapping[str, Any]],
    cutoff: str,
    model_trained_at: str,
) -> dict[str, Any]:
    """Enforce chronological separation and prevent prediction/source leakage."""
    boundary, trained = _instant(cutoff), _instant(model_trained_at)
    reasons: list[str] = []
    if boundary is None or trained is None:
        return {"state": "HELD", "reasons": ["CUTOFF_OR_TRAINED_AT_INVALID"], "can_execute": False}
    if trained > boundary:
        reasons.append("MODEL_TRAINED_AFTER_HOLDOUT_CUTOFF")

    train = list(train_rows)
    test = list(test_rows)
    train_ids = [str(r.get("prediction_id") or "") for r in train]
    test_ids = [str(r.get("prediction_id") or "") for r in test]
    if not train or not test:
        reasons.append("TRAIN_AND_TEST_ROWS_REQUIRED")
    if any(not item for item in train_ids + test_ids):
        reasons.append("PREDICTION_ID_MISSING")
    if len(set(train_ids)) != len(train_ids) or len(set(test_ids)) != len(test_ids):
        reasons.append("DUPLICATE_PREDICTION_ID")
    if set(train_ids).intersection(test_ids):
        reasons.append("TRAIN_TEST_PREDICTION_OVERLAP")

    for row in train:
        predicted = _instant(row.get("predicted_at"))
        settled = _instant(row.get("settled_at"))
        if predicted is None or predicted >= boundary:
            reasons.append("TRAIN_ROW_AT_OR_AFTER_CUTOFF")
            break
        if settled is None or settled >= boundary or settled < predicted:
            reasons.append("TRAIN_SETTLEMENT_NOT_BEFORE_CUTOFF")
            break
    for row in test:
        predicted = _instant(row.get("predicted_at"))
        settled = _instant(row.get("settled_at"))
        if predicted is None or predicted < boundary:
            reasons.append("TEST_ROW_BEFORE_CUTOFF")
            break
        if settled is None or settled < predicted:
            reasons.append("TEST_SETTLEMENT_INVALID")
            break

    train_sources = {str(r.get("source_snapshot_id") or "").strip() for r in train}
    test_sources = {str(r.get("source_snapshot_id") or "").strip() for r in test}
    if any(not source for source in train_sources | test_sources):
        reasons.append("SOURCE_SNAPSHOT_ID_MISSING")
    elif train_sources.intersection(test_sources):
        reasons.append("TRAIN_TEST_SOURCE_SNAPSHOT_OVERLAP")

    train_settlements = [_instant(row.get("settled_at")) for row in train]
    test_predictions = [_instant(row.get("predicted_at")) for row in test]
    valid_train_settlements = [value for value in train_settlements if value is not None]
    valid_test_predictions = [value for value in test_predictions if value is not None]
    latest_train_settlement = max(valid_train_settlements, default=None)
    earliest_test_prediction = min(valid_test_predictions, default=None)
    if any(value is None or value > trained for value in train_settlements):
        reasons.append("TRAIN_SETTLEMENT_AFTER_MODEL_FIT")
    if latest_train_settlement is None or earliest_test_prediction is None or earliest_test_prediction - latest_train_settlement < timedelta(hours=24):
        reasons.append("TEMPORAL_EMBARGO_24H_NOT_MET")

    return {
        "state": "PASS" if not reasons else "HELD",
        "reasons": reasons,
        "train_count": len(train),
        "test_count": len(test),
        "cutoff": cutoff,
        "model_trained_at": model_trained_at,
        "can_execute": False,
    }
