"""Backfill and verify the historical W3STD NBA raw source archive (#1950).

Operator-run tool for the owner-approved, #3200-dependent migration contract.
Without ``--apply`` it only verifies existing objects and metadata. With
``--apply`` it idempotently uploads the three canonical SportsDataverse CSV
objects to ``wow-nba-raw``, inserts snapshot rows, and binds completed training
rows. It never updates or deletes evidence, never publishes a probability and
never executes.

The tool requires ``SUPABASE_URL`` and ``SUPABASE_SERVICE_ROLE_KEY`` (or
``SUPABASE_SERVICE_KEY``) in the operator environment. It prints the receipt
JSON; exit code 0 means COMPLETE, 2 means INCOMPLETE, 3 means a typed failure.
``--receipt-out`` is written only for a COMPLETE receipt; an INCOMPLETE run is
printed but never persisted at the immutable receipt path. The manifest is
pinned to the canonical SHA-256 and cannot be swapped for a subset manifest.

Usage (from artifacts/wow-engine):
  python scripts/backfill_nba_w3std_historical_archive.py \
      --source-dir /path/to/nba_schedule_csvs \
      --git-commit-sha <40-hex-commit> \
      --receipt-out /path/to/archive_completeness_receipt.json \
      [--apply]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from v17.nba_w3std_historical_archive import (  # noqa: E402
    NbaHistoricalArchiveError,
    run_historical_archive_backfill,
    write_immutable_receipt,
)
from v17.nba_w3std_historical_source_manifest import (  # noqa: E402
    NbaHistoricalSourceManifestError,
    canonical_json,
)

DEFAULT_MANIFEST = (
    ENGINE_ROOT
    / "v17"
    / "datasets"
    / "nba_w3std_historical_source_manifest_2024_2026.json"
)


def _client():
    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get(
        "SUPABASE_SERVICE_KEY"
    )
    if not url or not key:
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_SUPABASE_CREDENTIALS_ABSENT"
        )
    try:
        from supabase import create_client
    except Exception as exc:  # noqa: BLE001
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_SUPABASE_CLIENT_UNAVAILABLE"
        ) from exc
    return create_client(url, key)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--git-commit-sha", required=True)
    parser.add_argument("--receipt-out", type=Path, default=None)
    parser.add_argument(
        "--verified-at",
        default=None,
        help="optional fixed ISO-8601 verification timestamp for reproducible receipts",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the idempotent archive backfill; default is verify-only",
    )
    args = parser.parse_args(argv)
    try:
        client = _client()
        result = run_historical_archive_backfill(
            client,
            manifest_path=args.manifest,
            source_dir=args.source_dir,
            git_commit_sha=args.git_commit_sha,
            apply=bool(args.apply),
            verified_at=args.verified_at,
        )
        receipt = result["receipt"]
        if args.receipt_out is not None:
            if receipt.get("status") == "COMPLETE":
                write_immutable_receipt(args.receipt_out, receipt)
            else:
                # Never persist an INCOMPLETE diagnostics record at the final
                # immutable receipt path; that would block a later COMPLETE
                # receipt as a conflict. The caller still receives the JSON.
                print(
                    "RECEIPT_NOT_PERSISTED status="
                    f"{receipt.get('status')} path={args.receipt_out}",
                    file=sys.stderr,
                )
    except (NbaHistoricalArchiveError, NbaHistoricalSourceManifestError) as exc:
        code = getattr(exc, "code", "NBA_HISTORICAL_ARCHIVE_FAILED")
        print(f"FAILED {code}: {exc}", file=sys.stderr)
        return 3
    print(canonical_json(receipt))
    return 0 if receipt.get("status") == "COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
