"""
WOW V17 Pregame Stage Orchestrator (Pipe 1 -> Multi-Sport Rescorer).

Destination in repo:
    artifacts/wow-engine/v17/experiments/run_pregame_stage_pipeline.py

Runs strictly BEFORE tipoff/kickoff in deterministic_only ($0) mode by default:
  1. Validates raw board CSV path and stamps Recorded_At_UTC (Patch-01 pregame proof).
  2. Hydrates board using Pipe 1 `hydrate_board_with_live_pregame_sources`
     (official NBA 15-min injury PDF, ESPN NBA/NCAAB/NFL/NHL summaries/weather/QB/OL,
     NHL goalie confirmation; strictly ALLOWED_FETCH_HOSTS).
  3. Rescores board using `rescore_prop_board` (two-stage exposure + NegBin copula / Gamma).
  4. Emits rescored CSV, raw board copy, hydration receipt JSON, and 64-hex SHA-256
     provenance manifest for automatic next-morning handoff to `wow_postslate_grader.py`.

GOVERNANCE INVARIANTS:
- custom_gpt_identity = WOW_BETTING_ENGINE
- runtime_generation = V17_ACTIVE
- terminal_authority = V17_TERMINAL_REDUCER
- can_execute = False
- production_change = False
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

import pandas as pd


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_pipe1_callables() -> Tuple[Callable[..., Any], Callable[..., Any]]:
    """Import Pipe 1 fetcher and rescorer from either in-repo `v17.*` or flat layout."""
    try:
        from v17.evidence.pregame_evidence_fetcher import (  # type: ignore
            hydrate_board_with_live_pregame_sources,
        )
        from v17.experiments.wow_multisport_prop_rescorer import (  # type: ignore
            rescore_prop_board,
        )
        return hydrate_board_with_live_pregame_sources, rescore_prop_board
    except ImportError:
        here = Path(__file__).resolve().parent
        engine_root = here.parent.parent
        for extra in (engine_root, engine_root / "v17" / "evidence", here):
            if extra.is_dir() and str(extra) not in sys.path:
                sys.path.insert(0, str(extra))
        from pregame_evidence_fetcher import (  # type: ignore
            hydrate_board_with_live_pregame_sources,
        )
        from wow_multisport_prop_rescorer import (  # type: ignore
            rescore_prop_board,
        )
        return hydrate_board_with_live_pregame_sources, rescore_prop_board


def run_pregame_stage(
    raw_board_csv: Path,
    out_dir: Path,
    *,
    mode: str = "deterministic_only",
    n_draws: int = 10000,
    seed: int = 42,
    reference_utc: Optional[datetime] = None,
    hydrate_fn: Optional[Callable[..., Any]] = None,
    rescore_fn: Optional[Callable[..., Any]] = None,
    git_commit_sha: str = "",
    workflow_run_id: str = "",
) -> Dict[str, Any]:
    """Execute pregame hydration + rescoring and write immutable SHA-256 artifacts."""
    if mode not in ("deterministic_only", "gemini"):
        raise ValueError(f"INVALID_PREGAME_MODE: unsupported mode {mode!r}")
    if not raw_board_csv.is_file() or raw_board_csv.is_symlink():
        raise FileNotFoundError(f"RAW_BOARD_CSV_MISSING_OR_SYMLINK: {raw_board_csv}")
    if n_draws < 1000 or n_draws > 100000:
        raise ValueError(f"INVALID_N_DRAWS: {n_draws} outside [1000, 100000]")

    now_utc = (reference_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    recorded_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    if hydrate_fn is None or rescore_fn is None:
        loaded_hydrate, loaded_rescore = _load_pipe1_callables()
        hydrate_fn = hydrate_fn or loaded_hydrate
        rescore_fn = rescore_fn or loaded_rescore

    board_df = pd.read_csv(raw_board_csv)
    if board_df.empty:
        raise ValueError("RAW_BOARD_CSV_EMPTY: cannot rescore 0-row board")

    hydrated_df, _evidence_map, hydration_receipt = hydrate_fn(
        board_df,
        mode=mode,
        reference_utc=now_utc,
    )
    rescored_df = rescore_fn(hydrated_df, n_draws=n_draws, seed=seed)

    # Stamp Patch-01 pregame capture timestamp & immutable governance markers
    rescored_df = rescored_df.copy()
    rescored_df["Recorded_At_UTC"] = recorded_iso
    rescored_df["can_execute"] = False
    rescored_df["terminal_authority"] = "V17_TERMINAL_REDUCER"

    out_dir.mkdir(parents=True, exist_ok=True)
    out_raw_copy = out_dir / "pregame_raw_board.csv"
    out_rescored = out_dir / "pregame_rescored_slate.csv"
    out_receipt = out_dir / "pregame_hydration_receipt.json"
    out_manifest = out_dir / "pregame_sha256_manifest.json"

    shutil.copyfile(raw_board_csv, out_raw_copy)
    rescored_df.to_csv(out_rescored, index=False)
    out_receipt.write_text(
        json.dumps(hydration_receipt if isinstance(hydration_receipt, dict) else {"receipt": str(hydration_receipt)}, indent=2, default=str) + "\n",
        encoding="utf-8",
    )

    hold_count = int((rescored_df["New_Status"] == "HOLD").sum()) if "New_Status" in rescored_df.columns else 0
    active_count = int(len(rescored_df) - hold_count)

    manifest = {
        "schema_version": 1,
        "recorded_at_utc": recorded_iso,
        "mode": mode,
        "n_draws": n_draws,
        "seed": seed,
        "git_commit_sha": git_commit_sha,
        "workflow_run_id": workflow_run_id,
        "source_raw_board_name": raw_board_csv.name,
        "row_count": int(len(rescored_df)),
        "active_watch_count": active_count,
        "hold_count": hold_count,
        "files": {
            "pregame_raw_board.csv": _sha256_file(out_raw_copy),
            "pregame_rescored_slate.csv": _sha256_file(out_rescored),
            "pregame_hydration_receipt.json": _sha256_file(out_receipt),
        },
        "raw_board_csv_sha256": _sha256_file(out_raw_copy),
        "rescored_csv_sha256": _sha256_file(out_rescored),
        "hydration_receipt_sha256": _sha256_file(out_receipt),
        "can_execute": False,
        "production_change": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }
    out_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="WOW V17 Pregame Stage Orchestrator (Pipe 1 Fetcher + Multi-Sport Rescorer)"
    )
    parser.add_argument("--raw-board", required=True, help="Path to pregame raw board CSV")
    parser.add_argument("--out-dir", required=True, help="Output directory for rescored slate + SHA-256 manifest")
    parser.add_argument(
        "--mode",
        default="deterministic_only",
        choices=("deterministic_only", "gemini"),
        help="Pipe 1 evidence hydration mode (default deterministic_only = $0)",
    )
    parser.add_argument("--n-draws", type=int, default=10000, help="Monte Carlo draws per prop (default 10000)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    args = parser.parse_args(argv)

    try:
        manifest = run_pregame_stage(
            raw_board_csv=Path(args.raw_board),
            out_dir=Path(args.out_dir),
            mode=args.mode,
            n_draws=args.n_draws,
            seed=args.seed,
            git_commit_sha=os.environ.get("GITHUB_SHA", ""),
            workflow_run_id=os.environ.get("GITHUB_RUN_ID", ""),
        )
    except Exception as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
