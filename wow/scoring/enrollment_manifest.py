import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def build_v17_producer_manifest(artifact_paths: dict[str, Path], out_path: Path) -> Path:
    enrolled = {}
    for sport, path in artifact_paths.items():
        art = json.loads(path.read_text())
        if art.get("can_execute") is not False or art.get("terminal_authority") != "V17_TERMINAL_REDUCER":
            raise ValueError(f"Governance lock mismatch in {path}")
        enrolled[sport] = {
            "artifact_path": str(path),
            "artifact_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "source_run_id": art["source_run_id"],
            "source_parquet_sha256": art["source_parquet_sha256"],
            "certified_markets": art["certified_candidate_markets"],
            "held_markets": [m for m, cfg in art["markets"].items() if not cfg.get("gate_passed")],
        }

    manifest = {
        "schema_version": "wow_v17_producer_enrollment_v1",
        "producer_id": "wow_offline_calibrator_v3",
        "enrolled_at_utc": datetime.now(timezone.utc).isoformat(),
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "sports": enrolled,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2))
    return out_path
