"""Deterministic, non-serving Post-Slate Drift Gate for Pipe 2 (WOW V17).

Reads one or more SHA-256-verified post-slate grading JSON receipts produced by
``wow_postslate_grader.py``, enforces minimum-sample stratified cohort gating per
``(sport, market, direction)`` so single-game misses never trigger challenger
experiments, and emits a deterministic JSON trigger packet compatible with
``.github/workflows/wow-v17-gemini-challenger.yml``.

Governance invariants:
- ``can_execute = False``
- ``production_change = False``
- ``evidence_only_no_probability_authority = True``
- ``terminal_authority = "V17_TERMINAL_REDUCER"``
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

ALLOWED_SPORTS: frozenset[str] = frozenset(
    {
        "nfl",
        "nba",
        "nhl",
        "ncaab",
        "ncaaf",
        "soccer",
        "tennis",
        "golf",
        "mma",
        "boxing",
        "cricket",
        "mlb",
        "wnba",
    }
)
MARKET_SLUG_RE = re.compile(r"^[a-z0-9_]{2,64}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"


class DriftGateIntegrityError(ValueError):
    """Raised when a post-slate receipt fails SHA-256 or schema verification."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        msg = f"{code}: {detail}" if detail else code
        super().__init__(msg)


@dataclass(frozen=True)
class DriftThresholds:
    """Stratified calibration drift thresholds for Pipe 2 challenger gating."""

    min_sample: int = 25
    max_brier: float = 0.2500
    max_log_loss: float = 0.6931
    max_crps: float = 3.5000
    max_pit_tail_rate: float = 0.3000
    pit_tail_cutoff: float = 0.1000
    max_fragile_win_rate: float = 0.3500


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_sidecar_digest(sidecar_path: Path) -> str:
    if not sidecar_path.is_file():
        raise DriftGateIntegrityError("RECEIPT_SHA256_MISSING", str(sidecar_path))
    raw = sidecar_path.read_text(encoding="utf-8").strip()
    token = raw.split()[0].lower() if raw else ""
    if not SHA256_RE.match(token):
        raise DriftGateIntegrityError("RECEIPT_SHA256_INVALID", str(sidecar_path))
    return token


def verify_and_load_receipt(
    receipt_path: Path,
    *,
    expected_sha256: str | None = None,
    require_sidecar: bool = True,
) -> dict[str, Any]:
    """Fail-closed loader verifying SHA-256 integrity before parsing JSON."""
    if not receipt_path.is_file():
        raise DriftGateIntegrityError("RECEIPT_FILE_MISSING", str(receipt_path))

    raw_bytes = receipt_path.read_bytes()
    actual_digest = hashlib.sha256(raw_bytes).hexdigest()

    if expected_sha256 is not None:
        target_digest = expected_sha256.strip().lower()
        if not SHA256_RE.match(target_digest):
            raise DriftGateIntegrityError("RECEIPT_SHA256_INVALID", "expected_sha256")
    elif require_sidecar:
        sidecar = Path(f"{receipt_path}.sha256")
        target_digest = _parse_sidecar_digest(sidecar)
    else:
        raise DriftGateIntegrityError("RECEIPT_SHA256_MISSING", str(receipt_path))

    if actual_digest != target_digest:
        raise DriftGateIntegrityError(
            "RECEIPT_SHA256_MISMATCH",
            f"expected={target_digest} actual={actual_digest}",
        )

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DriftGateIntegrityError("RECEIPT_JSON_INVALID", str(exc)) from exc

    if not isinstance(parsed, dict):
        raise DriftGateIntegrityError("RECEIPT_SCHEMA_INVALID", "root must be an object")

    return parsed


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _normalize_cohort_key(sport: Any, market: Any, direction: Any) -> tuple[str, str, str]:
    s = str(sport or "").strip().lower()
    m = str(market or "").strip().lower()
    d = str(direction or "").strip().upper()
    if s not in ALLOWED_SPORTS:
        raise DriftGateIntegrityError("INVALID_COHORT_SPORT", repr(sport))
    if not MARKET_SLUG_RE.match(m):
        raise DriftGateIntegrityError("INVALID_COHORT_MARKET", repr(market))
    if d not in {"MORE", "LESS", "OVER", "UNDER", "HOME", "AWAY", "ALL"}:
        raise DriftGateIntegrityError("INVALID_COHORT_DIRECTION", repr(direction))
    return s, m, d


def _extract_rows(receipt: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = receipt.get("rows")
    if rows is None:
        raise DriftGateIntegrityError("RECEIPT_ROWS_MISSING", "missing 'rows' array")
    if not isinstance(rows, list):
        raise DriftGateIntegrityError("RECEIPT_ROWS_INVALID", "'rows' must be a list")
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise DriftGateIntegrityError("RECEIPT_ROW_INVALID", f"row[{idx}] is not an object")
        out.append(dict(row))
    return out


def evaluate_postslate_drift(
    receipts: Sequence[Mapping[str, Any]],
    *,
    thresholds: DriftThresholds | None = None,
) -> dict[str, Any]:
    """Evaluate stratified post-slate drift across verified grading receipts."""
    cfg = thresholds or DriftThresholds()
    if not receipts:
        raise DriftGateIntegrityError("RECEIPTS_EMPTY", "at least one verified receipt is required")

    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}

    for receipt in receipts:
        default_sport = receipt.get("sport")
        default_market = receipt.get("market")
        for row in _extract_rows(receipt):
            sport = row.get("sport", default_sport)
            market = row.get("market", default_market)
            direction = row.get("direction", row.get("Side", row.get("side")))
            key = _normalize_cohort_key(sport, market, direction)

            acc = buckets.setdefault(
                key,
                {
                    "n_total": 0,
                    "n_non_push": 0,
                    "n_wins": 0,
                    "fragile_wins": 0,
                    "brier_sum": 0.0,
                    "brier_n": 0,
                    "log_loss_sum": 0.0,
                    "log_loss_n": 0,
                    "crps_sum": 0.0,
                    "crps_n": 0,
                    "pit_n": 0,
                    "pit_tail_n": 0,
                },
            )

            outcome = str(row.get("outcome", row.get("Outcome", ""))).strip().upper()
            acc["n_total"] += 1

            if outcome in {"WIN", "LOSS"}:
                acc["n_non_push"] += 1
            if outcome == "WIN":
                acc["n_wins"] += 1
                is_fragile = row.get("Is_Fragile_Win", row.get("is_fragile_win"))
                if isinstance(is_fragile, bool):
                    if is_fragile:
                        acc["fragile_wins"] += 1
                else:
                    signed_margin = row.get("Signed_Margin", row.get("signed_margin"))
                    sim_sd = row.get("Sim_SD", row.get("projected_std"))
                    if _is_finite_number(signed_margin) and _is_finite_number(sim_sd):
                        thresh = max(1.0, 0.15 * float(sim_sd))
                        if float(signed_margin) <= thresh + 1e-9:
                            acc["fragile_wins"] += 1

            brier = row.get("Brier", row.get("brier"))
            if outcome != "PUSH" and _is_finite_number(brier):
                acc["brier_sum"] += float(brier)
                acc["brier_n"] += 1

            ll = row.get("Log_Loss", row.get("log_loss"))
            if outcome != "PUSH" and _is_finite_number(ll):
                acc["log_loss_sum"] += float(ll)
                acc["log_loss_n"] += 1

            crps = row.get("CRPS", row.get("crps"))
            if _is_finite_number(crps):
                acc["crps_sum"] += float(crps)
                acc["crps_n"] += 1

            pit = row.get("Discrete_PIT", row.get("discrete_pit"))
            if _is_finite_number(pit):
                pit_f = float(pit)
                acc["pit_n"] += 1
                if pit_f <= cfg.pit_tail_cutoff or pit_f >= (1.0 - cfg.pit_tail_cutoff):
                    acc["pit_tail_n"] += 1

    cohort_results: list[dict[str, Any]] = []
    triggered: list[dict[str, Any]] = []
    all_reason_codes: set[str] = set()

    for (sport, market, direction), acc in sorted(buckets.items()):
        n_np = acc["n_non_push"]
        mean_brier = round(acc["brier_sum"] / acc["brier_n"], 4) if acc["brier_n"] > 0 else None
        mean_ll = round(acc["log_loss_sum"] / acc["log_loss_n"], 4) if acc["log_loss_n"] > 0 else None
        mean_crps = round(acc["crps_sum"] / acc["crps_n"], 4) if acc["crps_n"] > 0 else None
        pit_tail_rate = round(acc["pit_tail_n"] / acc["pit_n"], 4) if acc["pit_n"] > 0 else None
        fragile_rate = round(acc["fragile_wins"] / acc["n_wins"], 4) if acc["n_wins"] > 0 else 0.0

        metrics = {
            "n_total": acc["n_total"],
            "n_non_push": n_np,
            "n_wins": acc["n_wins"],
            "brier": mean_brier,
            "log_loss": mean_ll,
            "mean_crps": mean_crps,
            "pit_tail_rate": pit_tail_rate,
            "fragile_wins": acc["fragile_wins"],
            "fragile_win_rate": fragile_rate,
        }

        if n_np < cfg.min_sample:
            status = "INSUFFICIENT_SAMPLE"
            reasons = ["INSUFFICIENT_SAMPLE"]
            should_trigger = False
            dispatch_inputs = None
        else:
            reasons = []
            if mean_brier is not None and mean_brier > cfg.max_brier:
                reasons.append("DRIFT_BRIER_EXCEEDED")
            if mean_ll is not None and mean_ll > cfg.max_log_loss:
                reasons.append("DRIFT_LOG_LOSS_EXCEEDED")
            if mean_crps is not None and mean_crps > cfg.max_crps:
                reasons.append("DRIFT_CRPS_EXCEEDED")
            if pit_tail_rate is not None and pit_tail_rate > cfg.max_pit_tail_rate:
                reasons.append("DRIFT_PIT_TAIL_CONCENTRATION")
            if acc["n_wins"] > 0 and fragile_rate > cfg.max_fragile_win_rate:
                reasons.append("DRIFT_FRAGILE_WIN_RATE_EXCEEDED")

            if reasons:
                status = "DRIFT_DETECTED"
                should_trigger = True
                dispatch_inputs = {
                    "sport": sport,
                    "market": market,
                    "model": "auto",
                    "repair_pr": "",
                }
            else:
                status = "WITHIN_TOLERANCE"
                reasons = ["WITHIN_TOLERANCE"]
                should_trigger = False
                dispatch_inputs = None

        all_reason_codes.update(reasons)
        entry = {
            "sport": sport,
            "market": market,
            "direction": direction,
            "status": status,
            "trigger_pipe2": should_trigger,
            "reason_codes": reasons,
            "cohort_metrics": metrics,
            "pipe2_dispatch_inputs": dispatch_inputs,
        }
        cohort_results.append(entry)
        if should_trigger:
            triggered.append(entry)

    selected_dispatch: dict[str, str] | None = None
    if triggered:
        triggered.sort(
            key=lambda c: (
                -len(c["reason_codes"]),
                -(c["cohort_metrics"]["brier"] or 0.0),
                c["sport"],
                c["market"],
                c["direction"],
            )
        )
        selected_dispatch = triggered[0]["pipe2_dispatch_inputs"]

    packet: dict[str, Any] = {
        "schema_version": "wow_v17_postslate_drift_gate_v1",
        "can_execute": False,
        "production_change": False,
        "evidence_only_no_probability_authority": True,
        "terminal_authority": TERMINAL_AUTHORITY,
        "trigger_pipe2": bool(triggered),
        "reason_codes": sorted(all_reason_codes),
        "selected_dispatch_inputs": selected_dispatch,
        "cohorts": cohort_results,
    }
    packet["packet_sha256"] = _canonical_sha256(packet)
    return packet


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--receipt",
        dest="receipts",
        action="append",
        required=True,
        type=Path,
        help="Path to a SHA-256-verified post-slate grading JSON receipt (repeatable).",
    )
    parser.add_argument("--min-sample", type=int, default=25)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    loaded = [verify_and_load_receipt(p) for p in args.receipts]
    packet = evaluate_postslate_drift(
        loaded,
        thresholds=DriftThresholds(min_sample=args.min_sample),
    )
    rendered = json.dumps(packet, indent=2, sort_keys=True)
    if args.output is not None:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
