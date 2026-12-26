"""Real historical NCAAB certification replay for #1391 (research evidence only).

Run from artifacts/wow-engine with Python 3.11:

    python ../../docs/evidence/1391-ncaab-replay-split-2026-12-24/run_real_replay.py <rows_dir> <out.json>

<rows_dir> holds the V1 frozen rows exported with v1_rows_export.sql (any number of
JSON files, each a list of rows). V3 downloads its five pinned season files.

Each candidate is replayed twice: in the pinned runtime (the certification path)
and in-process on whatever BLAS kernel this machine picks by default. Nothing is
written to any database: the certification adapters run against an in-memory
fake that records the receipt it would have inserted.
"""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
import glob
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, os.getcwd())

from v17 import candidate_certification_evidence as cce  # noqa: E402
from v17 import ncaab_moneyline_replay as replay  # noqa: E402
from v17 import ncaab_team_state_v3_replay as v3  # noqa: E402
from v17.binary_candidate_lifecycle import train_binary_candidate  # noqa: E402
from v17.ncaab_replay_runtime import runtime_identity  # noqa: E402
import test_v17_ncaab_team_state_v3_replay as fakes  # noqa: E402  (in-memory DB only)

HERE = Path(__file__).resolve().parent


def blas(identity):
    return [p.get("architecture") for p in (identity or {}).get("threadpools", []) if p.get("user_api") == "blas"]


def summary(receipt):
    rec = replay._plain(receipt)
    o = rec.get("observed", {})
    return {
        "status": rec["status"], "mismatch_codes": sorted({m["code"] for m in rec["mismatches"]}),
        "numeric_runtime_profile": o.get("numeric_runtime_profile"), "blas_kernel": blas(o.get("numeric_runtime")),
        "child_runtime_identity": o.get("numeric_runtime"),
        "rows": o.get("rows_replayed") or o.get("training_rows"), "dataset_hash": o.get("dataset_hash"),
        "artifact_checksum": o.get("artifact_checksum"), "calibrator_sha256": o.get("calibrator_sha256"),
        "splits": o.get("splits"), "test_metrics": o.get("test_metrics"), "source_hashes": o.get("source_hashes"),
        "receipt_sha256": rec.get("receipt_sha256"),
    }


def in_process_refit(rows, *, model_family, feature_names, min_rows):
    fit = train_binary_candidate(rows, model_family=model_family, feature_names=tuple(feature_names), min_rows=min_rows)
    return {"dataset_hash": fit.dataset_hash, "artifact_payload": json.loads(json.dumps(dict(fit.artifact_payload))),
            "calibrator_payload": json.loads(json.dumps(dict(fit.calibrator_payload))), "metrics": asdict(fit.metrics),
            "runtime": runtime_identity()}


def adapter(result):
    keys = ("status", "replay_status", "source_review_status", "canonical_replay_status", "blockers")
    return {k: result.get(k) for k in keys}


def main(rows_dir: str, out_path: str) -> int:
    rows = [r for f in sorted(glob.glob(f"{rows_dir}/*.json")) for r in json.load(open(f))]
    ids = [r["training_row_id"] for r in rows]
    canonical = sorted(rows, key=lambda r: r["training_row_id"])
    v1 = json.load(open(HERE / "candidate_v1_364ee64c.json"))
    c3 = json.load(open(HERE / "candidate_v3_6f0b2b57.json"))
    out = {"replay_runtime_parent": runtime_identity(),
           "v1_rows": {"count": len(rows), "unique_ids": len(set(ids)),
                       "row_set_sha256": sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":"))
                                                .encode()).hexdigest()}}
    started = time.time()
    sha = replay.verifier_code_revision()
    out["v1_expected"] = {"dataset_hash": v1["training_dataset_hash"], "artifact_checksum": v1["artifact_checksum"],
                          "calibrator_sha256": replay._json_hash(v1["calibrator_payload"])}
    out["v1_pinned_runtime"] = summary(replay.verify_frozen_replay(
        v1, rows, expected_candidate_id=v1["candidate_id"], verifier_sha=sha, pinned_runtime=True))
    out["v1_default_kernel_in_process"] = summary(replay.verify_frozen_replay(
        v1, rows, expected_candidate_id=v1["candidate_id"], verifier_sha=sha))
    db = fakes._DB(v1, rows)
    out["v1_certification_dispatch"] = adapter(cce.verify_candidate_certification_evidence(db, v1["candidate_id"]))
    out["v1_receipts_recorded_in_memory_only"] = len(db.inserted)

    out["v3_expected"] = {"dataset_hash": c3["training_dataset_hash"], "artifact_checksum": c3["artifact_checksum"],
                          "calibrator_sha256": v3._hash(c3["calibrator_payload"])}
    out["v3_pinned_runtime"] = summary(v3.verify_v3_replay(c3))
    out["v3_default_kernel_in_process"] = summary(v3.verify_v3_replay(c3, refit=in_process_refit))
    db3 = fakes._DB(c3, [])
    out["v3_certification_dispatch"] = adapter(cce.verify_candidate_certification_evidence(db3, c3["candidate_id"]))
    out["v3_receipts_recorded_in_memory_only"] = len(db3.inserted)
    out["seconds"] = round(time.time() - started, 1)
    Path(out_path).write_text(json.dumps(out, indent=1, sort_keys=True, default=str) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "replay_runtime_parent"}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
