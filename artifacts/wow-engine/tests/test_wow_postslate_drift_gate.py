"""Unit and negative security tests for wow_postslate_drift_gate.py."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from v17.experiments.wow_postslate_drift_gate import (
    DriftGateIntegrityError,
    DriftThresholds,
    evaluate_postslate_drift,
    main,
    verify_and_load_receipt,
)


def _write_verified_receipt(tmp_path: Path, name: str, payload: dict) -> Path:
    path = tmp_path / name
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    Path(f"{path}.sha256").write_text(f"{digest}  {name}\n", encoding="utf-8")
    return path


def _make_row(
    *,
    sport: str = "nba",
    market: str = "player_pra",
    direction: str = "MORE",
    outcome: str = "LOSS",
    brier: float = 0.31,
    log_loss: float = 0.82,
    crps: float = 4.1,
    pit: float = 0.03,
    is_fragile: bool = False,
) -> dict:
    return {
        "sport": sport,
        "market": market,
        "direction": direction,
        "outcome": outcome,
        "Brier": brier,
        "Log_Loss": log_loss,
        "CRPS": crps,
        "Discrete_PIT": pit,
        "Is_Fragile_Win": is_fragile,
    }


def test_single_game_miss_fails_closed_to_insufficient_sample() -> None:
    receipt = {"rows": [_make_row(outcome="LOSS", brier=0.81, log_loss=2.1, crps=8.0, pit=0.01)]}
    packet = evaluate_postslate_drift([receipt], thresholds=DriftThresholds(min_sample=25))

    assert packet["trigger_pipe2"] is False
    assert packet["can_execute"] is False
    assert packet["production_change"] is False
    assert packet["evidence_only_no_probability_authority"] is True
    assert packet["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert packet["selected_dispatch_inputs"] is None
    assert packet["cohorts"][0]["status"] == "INSUFFICIENT_SAMPLE"
    assert packet["cohorts"][0]["reason_codes"] == ["INSUFFICIENT_SAMPLE"]


def test_tampered_and_missing_sha256_receipts_fail_closed(tmp_path: Path) -> None:
    valid_path = _write_verified_receipt(tmp_path, "slate_ok.json", {"rows": [_make_row()]})
    loaded = verify_and_load_receipt(valid_path)
    assert len(loaded["rows"]) == 1

    # Tamper with receipt bytes after sidecar generation
    valid_path.write_text('{"rows": []}', encoding="utf-8")
    with pytest.raises(DriftGateIntegrityError) as exc_mismatch:
        verify_and_load_receipt(valid_path)
    assert exc_mismatch.value.code == "RECEIPT_SHA256_MISMATCH"

    # Missing sidecar fails closed
    no_sidecar = tmp_path / "no_sidecar.json"
    no_sidecar.write_text('{"rows": []}', encoding="utf-8")
    with pytest.raises(DriftGateIntegrityError) as exc_missing:
        verify_and_load_receipt(no_sidecar)
    assert exc_missing.value.code == "RECEIPT_SHA256_MISSING"


def test_recurring_multi_slate_drift_emits_bounded_pipe2_packet(tmp_path: Path) -> None:
    slate_1 = {"rows": [_make_row(outcome="LOSS", brier=0.32, log_loss=0.85, crps=4.2, pit=0.04) for _ in range(15)]}
    slate_2 = {
        "rows": [
            _make_row(outcome="WIN", brier=0.28, log_loss=0.75, crps=3.9, pit=0.96, is_fragile=True)
            for _ in range(15)
        ]
    }
    p1 = _write_verified_receipt(tmp_path, "slate_1.json", slate_1)
    p2 = _write_verified_receipt(tmp_path, "slate_2.json", slate_2)
    out_path = tmp_path / "drift_packet.json"

    rc = main(["--receipt", str(p1), "--receipt", str(p2), "--min-sample", "25", "--output", str(out_path)])
    assert rc == 0

    packet = json.loads(out_path.read_text(encoding="utf-8"))
    assert packet["trigger_pipe2"] is True
    assert packet["can_execute"] is False
    assert packet["production_change"] is False
    assert packet["evidence_only_no_probability_authority"] is True
    assert packet["selected_dispatch_inputs"] == {
        "sport": "nba",
        "market": "player_pra",
        "model": "auto",
        "repair_pr": "",
    }
    cohort = packet["cohorts"][0]
    assert cohort["status"] == "DRIFT_DETECTED"
    assert set(cohort["reason_codes"]) == {
        "DRIFT_BRIER_EXCEEDED",
        "DRIFT_LOG_LOSS_EXCEEDED",
        "DRIFT_CRPS_EXCEEDED",
        "DRIFT_PIT_TAIL_CONCENTRATION",
        "DRIFT_FRAGILE_WIN_RATE_EXCEEDED",
    }
    assert len(packet["packet_sha256"]) == 64


def test_more_and_less_directions_are_never_pooled() -> None:
    more_rows = [_make_row(direction="MORE", outcome="WIN", brier=0.14, log_loss=0.45, crps=1.8, pit=0.50) for _ in range(30)]
    less_rows = [_make_row(direction="LESS", outcome="LOSS", brier=0.35, log_loss=0.95, crps=4.5, pit=0.02) for _ in range(30)]
    packet = evaluate_postslate_drift([{"rows": more_rows + less_rows}], thresholds=DriftThresholds(min_sample=25))

    by_dir = {c["direction"]: c for c in packet["cohorts"]}
    assert by_dir["MORE"]["status"] == "WITHIN_TOLERANCE"
    assert by_dir["MORE"]["trigger_pipe2"] is False
    assert by_dir["LESS"]["status"] == "DRIFT_DETECTED"
    assert by_dir["LESS"]["trigger_pipe2"] is True


def test_invalid_sport_or_market_fails_closed() -> None:
    bad_sport = {"rows": [_make_row(sport="unknown_league")]}
    with pytest.raises(DriftGateIntegrityError) as exc_sport:
        evaluate_postslate_drift([bad_sport])
    assert exc_sport.value.code == "INVALID_COHORT_SPORT"

    bad_market = {"rows": [_make_row(market="../escape")]}
    with pytest.raises(DriftGateIntegrityError) as exc_mkt:
        evaluate_postslate_drift([bad_market])
    assert exc_mkt.value.code == "INVALID_COHORT_MARKET"
