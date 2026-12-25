"""Unit and negative tests for build_postslate_drift_receipt.py + drift gate integration."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest

from v17.experiments.build_postslate_drift_receipt import (
    DriftReceiptAdapterError,
    build_receipt_payload,
    main as adapter_main,
    write_receipt_with_sidecar,
)
from v17.experiments.wow_postslate_drift_gate import (
    main as drift_gate_main,
    verify_and_load_receipt,
)

FIELDNAMES = [
    "Cohort",
    "Sport",
    "Market",
    "Graded_Side",
    "Outcome",
    "Signed_Margin",
    "Is_Fragile_Win",
    "Sim_SD",
    "Brier",
    "Log_Loss",
    "CRPS",
    "Discrete_PIT",
    "can_execute",
    "terminal_authority",
]


def _write_csv_and_manifest(tmp_path: Path, rows: list[dict[str, str]]) -> tuple[Path, Path]:
    csv_path = tmp_path / "postslate_graded_rows.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    digest = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    manifest_path = tmp_path / "postslate_sha256_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "graded_rows_csv_sha256": digest,
                "pregame_artifact_id": "999111",
                "can_execute": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
            }
        ),
        encoding="utf-8",
    )
    return csv_path, manifest_path


def _row(
    *,
    cohort: str = "RESCORED_TOP_10",
    sport: str = "NBA",
    market: str = "PRA",
    side: str = "MORE",
    outcome: str = "WIN",
    fragile: str = "True",
    brier: str = "0.28",
    ll: str = "0.75",
    crps: str = "3.9",
    pit: str = "0.96",
    can_execute: str = "False",
    auth: str = "V17_TERMINAL_REDUCER",
) -> dict[str, str]:
    return {
        "Cohort": cohort,
        "Sport": sport,
        "Market": market,
        "Graded_Side": side,
        "Outcome": outcome,
        "Signed_Margin": "0.5",
        "Is_Fragile_Win": fragile,
        "Sim_SD": "8.0",
        "Brier": brier,
        "Log_Loss": ll,
        "CRPS": crps,
        "Discrete_PIT": pit,
        "can_execute": can_execute,
        "terminal_authority": auth,
    }


def test_isolates_rescored_cohort_and_feeds_drift_gate_end_to_end(tmp_path: Path) -> None:
    rows = (
        [_row(cohort="ORIGINAL_TOP_10", side="LESS", outcome="LOSS", brier="0.90", ll="2.2") for _ in range(10)]
        + [_row(cohort="AVOIDED_ORIG_TOP_10_CUTS", side="LESS", outcome="LOSS", brier="0.90", ll="2.2") for _ in range(5)]
        + [_row(cohort="RESCORED_TOP_10", side="MORE", outcome="WIN", fragile="True") for _ in range(26)]
        + [_row(cohort="RESCORED_TOP_10", side="MORE", outcome="PUSH", fragile="False", brier="", ll="")]
    )
    csv_path, manifest_path = _write_csv_and_manifest(tmp_path, rows)
    receipt_path = tmp_path / "postslate_drift_receipt.json"
    packet_path = tmp_path / "postslate_drift_packet.json"

    assert (
        adapter_main(
            [
                "--graded-rows",
                str(csv_path),
                "--manifest",
                str(manifest_path),
                "--output",
                str(receipt_path),
            ]
        )
        == 0
    )

    loaded = verify_and_load_receipt(receipt_path)
    assert loaded["rows_included"] == 27
    assert loaded["rows_skipped_other_cohorts"] == 15
    assert loaded["pregame_artifact_id"] == "999111"
    assert loaded["rows"][0]["sport"] == "nba"
    assert loaded["rows"][0]["market"] == "player_pra"
    assert loaded["rows"][0]["Is_Fragile_Win"] is True
    assert loaded["rows"][-1]["Brier"] is None
    assert loaded["rows"][-1]["Log_Loss"] is None

    assert (
        drift_gate_main(
            [
                "--receipt",
                str(receipt_path),
                "--min-sample",
                "25",
                "--output",
                str(packet_path),
            ]
        )
        == 0
    )
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    assert packet["trigger_pipe2"] is True
    assert packet["can_execute"] is False
    assert packet["production_change"] is False
    assert packet["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert len(packet["cohorts"]) == 1
    assert packet["selected_dispatch_inputs"] == {
        "sport": "nba",
        "market": "player_pra",
        "model": "auto",
        "repair_pr": "",
    }


def test_tampered_csv_vs_manifest_fails_closed(tmp_path: Path) -> None:
    csv_path, manifest_path = _write_csv_and_manifest(tmp_path, [_row()])
    csv_path.write_text(csv_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(DriftReceiptAdapterError) as exc:
        build_receipt_payload(csv_path, manifest_json=manifest_path)
    assert exc.value.code == "GRADED_ROWS_CSV_SHA256_MISMATCH"


def test_can_execute_true_or_bad_authority_fails_closed(tmp_path: Path) -> None:
    csv_exec, man_exec = _write_csv_and_manifest(tmp_path, [_row(can_execute="True")])
    with pytest.raises(DriftReceiptAdapterError) as exc1:
        build_receipt_payload(csv_exec, manifest_json=man_exec)
    assert exc1.value.code == "ROW_CAN_EXECUTE_FORBIDDEN"

    csv_auth, man_auth = _write_csv_and_manifest(tmp_path, [_row(auth="OTHER")])
    with pytest.raises(DriftReceiptAdapterError) as exc2:
        build_receipt_payload(csv_auth, manifest_json=man_auth)
    assert exc2.value.code == "ROW_TERMINAL_AUTHORITY_INVALID"


def test_empty_rescored_cohort_emits_clean_no_trigger_packet(tmp_path: Path) -> None:
    csv_path, manifest_path = _write_csv_and_manifest(
        tmp_path,
        [_row(cohort="ORIGINAL_TOP_10")],
    )
    payload = build_receipt_payload(csv_path, manifest_json=manifest_path)
    assert payload["rows_included"] == 0
    assert payload["rows_skipped_other_cohorts"] == 1
    receipt_path = tmp_path / "empty_receipt.json"
    packet_path = tmp_path / "empty_packet.json"
    write_receipt_with_sidecar(payload, receipt_path)
    assert drift_gate_main(["--receipt", str(receipt_path), "--min-sample", "25", "--output", str(packet_path)]) == 0
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    assert packet["trigger_pipe2"] is False
    assert packet["cohorts"] == []
    assert packet["selected_dispatch_inputs"] is None
