"""Read-only independent certification runner (WOW-MTCE-001 hours 24–48).

Verifies candidate receipts without self-certification or auto-promotion.
Reuses ``challenger_evaluator`` for champion-vs-challenger comparisons and
existing sport replay modules when a DB handle is supplied. Fail-closed;
``can_execute`` remains false.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping, Sequence

from v17.challenger_evaluator import EvaluatorInputError, evaluate

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
RUNNER_VERSION = "V17_INDEPENDENT_CERTIFICATION_RUNNER_V1"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _packet(
    *,
    status: str,
    code: str | None = None,
    checks: Mapping[str, Any] | None = None,
    comparison: Mapping[str, Any] | None = None,
    replay: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    body = {
        "runner_version": RUNNER_VERSION,
        "status": status,
        "code": code,
        "checks": dict(checks or {}),
        "champion_challenger": dict(comparison or {}),
        "replay": dict(replay or {}),
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "production_acceptance_status": "NOT_PERFORMED",
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    body["certification_receipt_sha256"] = _sha256(body)
    return body


def verify_candidate_receipt(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Schema / inertness / identity checks on a trainer receipt."""
    checks: dict[str, Any] = {}
    required = (
        "trainer_version",
        "route",
        "source_head_sha",
        "status",
        "receipt_sha256",
        "can_execute",
        "terminal_authority",
        "automatic_certification",
        "automatic_promotion",
        "probability_publishable",
    )
    missing = [key for key in required if key not in candidate]
    checks["required_fields_present"] = not missing
    checks["missing_fields"] = missing

    sha = str(candidate.get("source_head_sha") or "").strip().lower()
    checks["source_head_sha_valid"] = _SHA40.fullmatch(sha) is not None

    receipt_hash = str(candidate.get("receipt_sha256") or "").strip().lower()
    checks["receipt_hash_format_valid"] = _SHA256.fullmatch(receipt_hash) is not None

    # Recompute excluding the hash field itself.
    recomputed_body = {k: v for k, v in candidate.items() if k != "receipt_sha256"}
    expected = _sha256(recomputed_body)
    checks["receipt_hash_matches"] = receipt_hash == expected
    checks["observed_receipt_sha256"] = expected

    inert_ok = (
        candidate.get("can_execute") is False
        and candidate.get("automatic_certification") is False
        and candidate.get("automatic_promotion") is False
        and candidate.get("probability_publishable") is False
        and candidate.get("terminal_authority") == TERMINAL_AUTHORITY
    )
    checks["inertness_preserved"] = inert_ok

    artifact = candidate.get("artifact") or {}
    feature_names = list((artifact.get("feature_names") or []))
    checks["feature_schema_present"] = bool(feature_names) or candidate.get("status") != "RESEARCH_CANDIDATE_TRAINED"
    if artifact.get("dataset_hash"):
        checks["dataset_hash_format_valid"] = _SHA256.fullmatch(str(artifact["dataset_hash"]).lower()) is not None
    else:
        checks["dataset_hash_format_valid"] = candidate.get("status") != "RESEARCH_CANDIDATE_TRAINED"

    # Leakage / chronology markers already enforced by binary lifecycle; surface them.
    evidence = candidate.get("evidence") or {}
    checks["pregame_claim_absent"] = evidence.get("pregame_claim") is not True
    checks["historic_not_labeled_pregame"] = evidence.get("historic_reconstruction_as_pregame") is not True

    route = candidate.get("route") or {}
    surface = str(route.get("surface") or "").upper()
    if surface == "PROP":
        # Prop routes must keep WOW_PROP_LANE identity and never claim authentic offers.
        checks["prop_lane_declared"] = evidence.get("lane") == "WOW_PROP_LANE"
        checks["prop_offers_not_authentic"] = evidence.get("authentic_historical_offer") is not True
        checks["prop_not_immutable_pregame"] = evidence.get("immutable_pregame_receipt") is not True
        checks["prop_stat_present"] = bool(str(evidence.get("stat") or "").strip())
    else:
        checks["prop_lane_declared"] = True
        checks["prop_offers_not_authentic"] = True
        checks["prop_not_immutable_pregame"] = True
        checks["prop_stat_present"] = True

    metrics = artifact.get("metrics") or {}
    if candidate.get("status") == "RESEARCH_CANDIDATE_TRAINED":
        checks["holdout_sample_present"] = int(metrics.get("test_n") or 0) >= 50
        checks["brier_present"] = metrics.get("calibrated_brier") is not None
        checks["log_loss_or_brier_baseline"] = (
            metrics.get("baseline_brier") is not None or metrics.get("log_loss") is not None
        )
    else:
        checks["holdout_sample_present"] = True
        checks["brier_present"] = True
        checks["log_loss_or_brier_baseline"] = True

    failed = [
        name
        for name, ok in checks.items()
        if name
        not in {"missing_fields", "observed_receipt_sha256"}
        and ok is False
    ]
    if failed:
        return _packet(status="HOLD", code="CERT_CANDIDATE_RECEIPT_INVALID", checks={**checks, "failed": failed})
    return _packet(status="CANDIDATE_RECEIPT_VERIFIED", checks=checks)


def detect_row_leakage(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fail closed if feature_as_of is not strictly before event_start_time."""
    violations: list[str] = []
    for raw in rows:
        row_id = str(raw.get("row_id") or raw.get("event_id") or "").strip() or "unknown"
        feature_as_of = str(raw.get("feature_as_of") or "")
        event_start = str(raw.get("event_start_time") or raw.get("forecast_at") or "")
        if not feature_as_of or not event_start:
            continue
        if feature_as_of.replace("Z", "+00:00") >= event_start.replace("Z", "+00:00"):
            violations.append(row_id)
    return {
        "leakage_violations": violations,
        "leakage_free": not violations,
        "row_count": len(rows),
    }


def compare_champion_challenger(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Reuse the shared challenger evaluator on identical chronological holdout rows."""
    try:
        packet = evaluate(rows)
    except EvaluatorInputError as exc:
        return _packet(status="HOLD", code="CERT_COMPARISON_INPUT_INVALID", checks={"error": str(exc)})
    if packet.get("can_execute") is not False:
        return _packet(status="HOLD", code="CERT_COMPARISON_INERTNESS_VIOLATION", comparison=packet)
    return _packet(
        status="COMPARISON_COMPLETE",
        comparison=packet,
        checks={"recommendation": packet.get("recommendation"), "evaluator_version": packet.get("evaluator_version")},
    )


def run_independent_certification(
    *,
    candidate: Mapping[str, Any] | None = None,
    paired_rows: Sequence[Mapping[str, Any]] | None = None,
    training_rows: Sequence[Mapping[str, Any]] | None = None,
    db: Any | None = None,
    sport: str | None = None,
) -> dict[str, Any]:
    """Compose receipt verification, leakage detection, comparison, and optional replay."""
    sections: dict[str, Any] = {}
    codes: list[str] = []

    if candidate is not None:
        receipt_result = verify_candidate_receipt(candidate)
        sections["candidate_receipt"] = receipt_result
        if receipt_result["status"] != "CANDIDATE_RECEIPT_VERIFIED":
            codes.append(str(receipt_result.get("code") or "CERT_CANDIDATE_RECEIPT_INVALID"))

    if training_rows is not None:
        leakage = detect_row_leakage(training_rows)
        sections["leakage"] = leakage
        if not leakage["leakage_free"]:
            codes.append("CERT_TEMPORAL_LEAKAGE")

    if paired_rows is not None:
        comparison = compare_champion_challenger(paired_rows)
        sections["comparison"] = comparison
        if comparison["status"] != "COMPARISON_COMPLETE":
            codes.append(str(comparison.get("code") or "CERT_COMPARISON_FAILED"))

    replay_section: dict[str, Any] | None = None
    if db is not None and str(sport or "").upper() == "NBA":
        from v17.nba_team_event_certification_replay import run_nba_team_event_certification_replay

        try:
            replay_section = dict(run_nba_team_event_certification_replay(db))
            replay_section["runner_invocation"] = "nba_team_event_certification_replay"
        except Exception as exc:  # noqa: BLE001 - keep provider errors typed
            replay_section = {
                "status": "HOLD",
                "code": "CERT_NBA_REPLAY_EXCEPTION",
                "error_type": type(exc).__name__,
            }
            codes.append("CERT_NBA_REPLAY_EXCEPTION")
        sections["replay"] = replay_section

    if not sections:
        return _packet(status="HOLD", code="CERT_NO_INPUTS")

    if codes:
        return _packet(
            status="HOLD",
            code=codes[0],
            checks={"failed_codes": codes, "sections": {k: v.get("status") for k, v in sections.items() if isinstance(v, Mapping)}},
            comparison=(sections.get("comparison") or {}).get("champion_challenger")
            if isinstance(sections.get("comparison"), Mapping)
            else None,
            replay=replay_section or {"status": "NOT_RUN"},
        )

    return _packet(
        status="INDEPENDENT_CERTIFICATION_PASS_RESEARCH",
        checks={
            "sections": {k: (v.get("status") if isinstance(v, Mapping) else v) for k, v in sections.items()},
            "note": "Research/certification evidence only; not production promotion",
        },
        comparison=(sections.get("comparison") or {}).get("champion_challenger")
        if isinstance(sections.get("comparison"), Mapping)
        else sections.get("comparison"),
        replay=replay_section or {"status": "NOT_RUN"},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 independent certification runner")
    parser.add_argument("--candidate-json", default="")
    parser.add_argument("--paired-rows-json", default="")
    parser.add_argument("--training-rows-json", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    candidate = None
    paired_rows = None
    training_rows = None
    if args.candidate_json:
        candidate = json.loads(Path(args.candidate_json).read_text(encoding="utf-8"))
    if args.paired_rows_json:
        paired_rows = json.loads(Path(args.paired_rows_json).read_text(encoding="utf-8"))
    if args.training_rows_json:
        training_rows = json.loads(Path(args.training_rows_json).read_text(encoding="utf-8"))

    result = run_independent_certification(
        candidate=candidate,
        paired_rows=paired_rows,
        training_rows=training_rows,
    )
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result.get("status") == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH" else 2


if __name__ == "__main__":
    sys.exit(main())
