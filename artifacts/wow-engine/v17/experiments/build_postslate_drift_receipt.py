"""Convert wow_postslate_grader.py CSV output into a SHA-256-verified drift receipt.

Strictly isolates ``RESCORED_TOP_10`` rows (never pooling ``ORIGINAL_TOP_10`` or
``AVOIDED_ORIG_TOP_10_CUTS``), optionally verifies the graded CSV digest against
Stage 2's ``postslate_sha256_manifest.json``, normalizes market slugs and CSV
booleans/floats for ``wow_postslate_drift_gate.py``, and emits a ``.sha256`` sidecar.

Governance invariants:
- ``can_execute = False``
- ``production_change = False``
- ``evidence_only_no_probability_authority = True``
- ``terminal_authority = "V17_TERMINAL_REDUCER"``
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
TARGET_COHORT = "RESCORED_TOP_10"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MARKET_SLUG_RE = re.compile(r"^[a-z0-9_]{2,64}$")

MARKET_ALIASES: dict[str, str] = {
    "PRA": "player_pra",
    "PTS": "player_points",
    "POINTS": "player_points",
    "REB": "player_rebounds",
    "REBOUNDS": "player_rebounds",
    "AST": "player_assists",
    "ASSISTS": "player_assists",
    "PR": "player_pr",
    "PA": "player_pa",
    "RA": "player_ra",
}

REQUIRED_COLUMNS: frozenset[str] = frozenset(
    {
        "Cohort",
        "Sport",
        "Market",
        "Graded_Side",
        "Outcome",
        "Is_Fragile_Win",
        "can_execute",
        "terminal_authority",
    }
)


class DriftReceiptAdapterError(ValueError):
    """Fail-closed adapter error for invalid CSV rows or manifest mismatches."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_bool(raw: Any, field: str) -> bool:
    val = str(raw or "").strip().lower()
    if val == "true":
        return True
    if val == "false":
        return False
    raise DriftReceiptAdapterError("INVALID_BOOLEAN_FIELD", f"{field}={raw!r}")


def _parse_optional_float(raw: Any, field: str) -> float | None:
    text = str(raw or "").strip()
    if not text or text.lower() in {"nan", "none", "null"}:
        return None
    try:
        value = float(text)
    except ValueError as exc:
        raise DriftReceiptAdapterError("INVALID_NUMERIC_FIELD", f"{field}={raw!r}") from exc
    if not math.isfinite(value):
        raise DriftReceiptAdapterError("NON_FINITE_NUMERIC_FIELD", f"{field}={raw!r}")
    return value


def _normalize_market_slug(raw: Any) -> str:
    upper = str(raw or "").strip().upper()
    if upper in MARKET_ALIASES:
        return MARKET_ALIASES[upper]
    slug = re.sub(r"[^a-z0-9]+", "_", upper.lower()).strip("_")
    if not MARKET_SLUG_RE.match(slug):
        raise DriftReceiptAdapterError("INVALID_MARKET_SLUG", repr(raw))
    return slug


def build_receipt_payload(
    graded_rows_csv: Path,
    *,
    manifest_json: Path | None = None,
    pregame_artifact_id: str | None = None,
    cohort: str = TARGET_COHORT,
) -> dict[str, Any]:
    if not graded_rows_csv.is_file() or graded_rows_csv.is_symlink():
        raise DriftReceiptAdapterError("GRADED_ROWS_CSV_MISSING", str(graded_rows_csv))

    raw_bytes = graded_rows_csv.read_bytes()
    csv_sha256 = _sha256_bytes(raw_bytes)

    if manifest_json is not None:
        if not manifest_json.is_file() or manifest_json.is_symlink():
            raise DriftReceiptAdapterError("POSTSLATE_MANIFEST_MISSING", str(manifest_json))
        manifest = json.loads(manifest_json.read_text(encoding="utf-8"))
        if manifest.get("can_execute") is not False or manifest.get("terminal_authority") != TERMINAL_AUTHORITY:
            raise DriftReceiptAdapterError("POSTSLATE_MANIFEST_INVARIANT_VIOLATION")
        expected_sha = str(manifest.get("graded_rows_csv_sha256", "")).strip().lower()
        if not SHA256_RE.match(expected_sha) or expected_sha != csv_sha256:
            raise DriftReceiptAdapterError(
                "GRADED_ROWS_CSV_SHA256_MISMATCH",
                f"expected={expected_sha} actual={csv_sha256}",
            )
        if not pregame_artifact_id:
            pregame_artifact_id = manifest.get("pregame_artifact_id")

    text = raw_bytes.decode("utf-8")
    reader = csv.DictReader(text.splitlines())
    fieldnames = set(reader.fieldnames or [])
    missing_cols = sorted(REQUIRED_COLUMNS - fieldnames)
    if missing_cols:
        raise DriftReceiptAdapterError("REQUIRED_COLUMNS_MISSING", ",".join(missing_cols))

    rows: list[dict[str, Any]] = []
    skipped_other_cohorts = 0
    for idx, raw_row in enumerate(reader, start=1):
        row_cohort = str(raw_row.get("Cohort", "")).strip()
        if row_cohort != cohort:
            skipped_other_cohorts += 1
            continue

        if _parse_bool(raw_row.get("can_execute"), f"row[{idx}].can_execute") is not False:
            raise DriftReceiptAdapterError("ROW_CAN_EXECUTE_FORBIDDEN", f"row={idx}")
        row_auth = str(raw_row.get("terminal_authority", "")).strip()
        if row_auth != TERMINAL_AUTHORITY:
            raise DriftReceiptAdapterError("ROW_TERMINAL_AUTHORITY_INVALID", f"row={idx} auth={row_auth!r}")

        sport = str(raw_row.get("Sport", "")).strip().lower()
        if not sport:
            raise DriftReceiptAdapterError("ROW_SPORT_MISSING", f"row={idx}")
        market = _normalize_market_slug(raw_row.get("Market", ""))
        direction = str(raw_row.get("Graded_Side", "")).strip().upper()
        outcome = str(raw_row.get("Outcome", "")).strip().upper()
        if outcome not in {"WIN", "LOSS", "PUSH"}:
            raise DriftReceiptAdapterError("ROW_OUTCOME_INVALID", f"row={idx} outcome={outcome!r}")

        is_fragile = _parse_bool(raw_row.get("Is_Fragile_Win"), f"row[{idx}].Is_Fragile_Win")
        if outcome != "WIN":
            is_fragile = False

        rows.append(
            {
                "sport": sport,
                "market": market,
                "direction": direction,
                "outcome": outcome,
                "Is_Fragile_Win": is_fragile,
                "Signed_Margin": _parse_optional_float(raw_row.get("Signed_Margin"), f"row[{idx}].Signed_Margin"),
                "Sim_SD": _parse_optional_float(raw_row.get("Sim_SD"), f"row[{idx}].Sim_SD"),
                "Brier": _parse_optional_float(raw_row.get("Brier"), f"row[{idx}].Brier"),
                "Log_Loss": _parse_optional_float(raw_row.get("Log_Loss"), f"row[{idx}].Log_Loss"),
                "CRPS": _parse_optional_float(raw_row.get("CRPS"), f"row[{idx}].CRPS"),
                "Discrete_PIT": _parse_optional_float(raw_row.get("Discrete_PIT"), f"row[{idx}].Discrete_PIT"),
            }
        )

    return {
        "schema_version": "wow_v17_postslate_drift_receipt_v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cohort_filter": cohort,
        "source_graded_rows_csv_sha256": csv_sha256,
        "pregame_artifact_id": str(pregame_artifact_id) if pregame_artifact_id else None,
        "rows_included": len(rows),
        "rows_skipped_other_cohorts": skipped_other_cohorts,
        "can_execute": False,
        "production_change": False,
        "evidence_only_no_probability_authority": True,
        "terminal_authority": TERMINAL_AUTHORITY,
        "rows": rows,
    }


def write_receipt_with_sidecar(payload: dict[str, Any], output_path: Path) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    output_path.write_bytes(rendered)
    digest = _sha256_bytes(rendered)
    sidecar = Path(f"{output_path}.sha256")
    sidecar.write_text(f"{digest}  {output_path.name}\n", encoding="utf-8")
    return digest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graded-rows", required=True, type=Path)
    parser.add_argument("--manifest", default=None, type=Path)
    parser.add_argument("--pregame-artifact-id", default="", type=str)
    parser.add_argument("--cohort", default=TARGET_COHORT, type=str)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    payload = build_receipt_payload(
        args.graded_rows,
        manifest_json=args.manifest,
        pregame_artifact_id=(args.pregame_artifact_id.strip() or None),
        cohort=args.cohort,
    )
    digest = write_receipt_with_sidecar(payload, args.output)
    print(
        f"DRIFT_RECEIPT_WRITTEN path={args.output} rows={payload['rows_included']} "
        f"skipped={payload['rows_skipped_other_cohorts']} sha256={digest}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
