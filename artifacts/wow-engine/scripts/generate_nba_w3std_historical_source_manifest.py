"""Generate the canonical historical W3STD NBA source manifest (#1950).

Reads the three hash-pinned SportsDataverse/ESPN NBA schedule release files
(2024, 2025, 2026 = ending year), checks them against the pinned season/event
manifest and fixed-window corpus manifest, and writes a deterministic compact
manifest with the expected standings game count and row-hash digests.

Stdlib only. No database or bucket write. can_execute=False.

Usage (from artifacts/wow-engine):
  python scripts/generate_nba_w3std_historical_source_manifest.py \
      --data-dir /path/to/nba_schedule_csvs \
      --out v17/datasets/nba_w3std_historical_source_manifest_2024_2026.json
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from v17.nba_w3std_historical_source_manifest import (  # noqa: E402
    CORPUS_MANIFEST_RELATIVE_PATH,
    EVENT_MANIFEST_RELATIVE_PATH,
    SEASONS,
    NbaHistoricalSourceManifestError,
    build_manifest,
    manifest_bytes,
    source_file_name,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--event-manifest",
        type=Path,
        default=ENGINE_ROOT / EVENT_MANIFEST_RELATIVE_PATH,
    )
    parser.add_argument(
        "--corpus-manifest",
        type=Path,
        default=ENGINE_ROOT / CORPUS_MANIFEST_RELATIVE_PATH,
    )
    args = parser.parse_args(argv)
    try:
        raw_by_season = {
            season: (args.data_dir / source_file_name(season)).read_bytes()
            for season in SEASONS
        }
        manifest = build_manifest(
            raw_by_season,
            args.event_manifest.read_bytes(),
            corpus_manifest_bytes=args.corpus_manifest.read_bytes(),
        )
    except (OSError, NbaHistoricalSourceManifestError) as exc:
        code = getattr(exc, "code", "NBA_SOURCE_FILE_READ_FAILED")
        print(f"FAILED {code}: {exc}", file=sys.stderr)
        return 2
    payload = manifest_bytes(manifest)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    print("MANIFEST_SHA256", digest)
    print("EXPECTED_STANDINGS_GAME_COUNT", manifest["expected_standings_game_count"])
    print("EXPECTED_COMPLETED_GAME_COUNT", manifest["expected_completed_game_count"])
    print("EXCLUDED_NONSTANDINGS_COUNT", manifest["excluded_nonstandings_count"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
