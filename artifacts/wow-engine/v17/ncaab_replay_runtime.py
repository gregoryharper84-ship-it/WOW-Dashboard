"""Pinned numerical runtime for NCAAB certification replays (#1391, #1644).

A refit of the same rows gives byte-identical artifacts only when the Python
version, the numerical libraries and the OpenBLAS kernel are the same. On
GitHub's AVX-512 runners OpenBLAS picks its SkylakeX kernel and the frozen
NCAAB artifact differs in 19 of 79 values (largest 3.4e-15); with the Haswell
kernel it matches exactly (#3307, run 50860177490).

So the certification refit runs in a fresh Python process whose kernel and
thread count are fixed before numpy is imported. The child checks the actual
runtime before fitting and refuses to fit if anything differs from the
profile. Nothing here relaxes a checksum: the caller still compares exact
hashes, and an unsupported runtime is a typed hold, never a pass.
"""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import pickle
import subprocess
import sys
import tempfile
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False

PROFILE_ID = "NCAAB_REPLAY_RUNTIME_PY311_OPENBLAS_HASWELL_1T_V1"
PROFILE: Mapping[str, Any] = {
    "profile_id": PROFILE_ID,
    "python": "3.11",
    "numpy": "2.4.6",
    "scipy": "1.17.1",
    "scikit_learn": "1.9.1",
    "openblas_architecture": "Haswell",
    "num_threads": 1,
}
PINNED_ENV: Mapping[str, str] = {
    "OPENBLAS_CORETYPE": "Haswell",
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
}
DEFAULT_TIMEOUT_SECONDS = 600
ENGINE_DIR = Path(__file__).resolve().parent.parent


class ReplayRuntimeUnsupported(RuntimeError):
    """The pinned runtime could not be established or verified."""

    def __init__(self, code: str, detail: Any = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def runtime_identity() -> dict[str, Any]:
    """Observed runtime facts of THIS process (no paths, hosts or secrets)."""
    import platform

    import numpy
    import scipy
    import sklearn
    from threadpoolctl import threadpool_info

    pools = []
    for pool in threadpool_info():
        pools.append({key: pool.get(key) for key in ("internal_api", "user_api", "architecture", "num_threads", "version")})
    return {
        "python": platform.python_version(),
        "numpy": numpy.__version__,
        "scipy": scipy.__version__,
        "scikit_learn": sklearn.__version__,
        "threadpools": sorted(pools, key=lambda item: json.dumps(item, sort_keys=True, default=str)),
        "env": {key: os.environ.get(key) for key in PINNED_ENV},
    }


def profile_violations(identity: Mapping[str, Any], profile: Mapping[str, Any] = PROFILE) -> list[str]:
    """Every way the observed runtime differs from the profile; empty means pinned."""
    issues: list[str] = []
    python = str(identity.get("python") or "")
    if ".".join(python.split(".")[:2]) != profile["python"]:
        issues.append(f"PYTHON:{python}")
    for key in ("numpy", "scipy", "scikit_learn"):
        if identity.get(key) != profile[key]:
            issues.append(f"{key.upper()}:{identity.get(key)}")
    for key, value in PINNED_ENV.items():
        if (identity.get("env") or {}).get(key) != value:
            issues.append(f"ENV:{key}")
    blas = [pool for pool in identity.get("threadpools") or [] if pool.get("user_api") == "blas"]
    if not blas:
        issues.append("BLAS:NONE")
    for pool in blas:
        if pool.get("internal_api") != "openblas":
            issues.append(f"BLAS_LIBRARY:{pool.get('internal_api')}")
        if pool.get("architecture") != profile["openblas_architecture"]:
            issues.append(f"BLAS_ARCHITECTURE:{pool.get('architecture')}")
    for pool in identity.get("threadpools") or []:
        if pool.get("num_threads") != profile["num_threads"]:
            issues.append(f"THREADS:{pool.get('internal_api')}={pool.get('num_threads')}")
    return sorted(set(issues))


def refit_in_pinned_runtime(rows: Sequence[Any], *, model_family: str, feature_names: Sequence[str],
                            min_rows: int = 500, timeout: int = DEFAULT_TIMEOUT_SECONDS,
                            python: str | None = None) -> dict[str, Any]:
    """Fit ``train_binary_candidate`` in a fresh, pinned process and return its outputs.

    Returns plain JSON values: dataset_hash, artifact_payload, calibrator_payload,
    metrics, test window, research screen and the verified runtime identity.
    Raises ReplayRuntimeUnsupported when the runtime cannot be pinned, and
    re-raises the trainer's own typed error code as ``REFIT_FAILED:<code>``.
    """
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("OPENBLAS_", "OMP_", "MKL_", "GOTO", "PYTHONPATH"))}
    env.update(PINNED_ENV)
    env["PYTHONPATH"] = str(ENGINE_DIR)
    with tempfile.TemporaryDirectory(prefix="ncaab-replay-") as tmp:
        inputs, output = Path(tmp) / "inputs.pickle", Path(tmp) / "output.json"
        inputs.write_bytes(pickle.dumps({
            "rows": list(rows), "model_family": model_family,
            "feature_names": list(feature_names), "min_rows": int(min_rows),
        }))
        try:
            done = subprocess.run(
                [python or sys.executable, "-m", "v17.ncaab_replay_runtime", str(inputs), str(output)],
                cwd=str(ENGINE_DIR), env=env, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_TIMEOUT", timeout) from exc
        except OSError as exc:
            raise ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_START_FAILED", type(exc).__name__) from exc
        if not output.exists():
            raise ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_NO_RESULT", f"exit={done.returncode}")
        try:
            result = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            # Truncated or malformed child output is a typed hold, never a raw parse error.
            raise ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_RESULT_INVALID",
                                           f"UNPARSEABLE:{type(exc).__name__}") from exc
    return _checked_result(result, done.returncode)


_SHA256_HEX = frozenset("0123456789abcdef")


def _result_invalid(detail: str) -> ReplayRuntimeUnsupported:
    return ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_RESULT_INVALID", detail)


def _checked_result(result: Any, returncode: int) -> dict[str, Any]:
    """Accept only the exact result shapes the child writes; anything else is RESULT_INVALID."""
    if not isinstance(result, dict):
        raise _result_invalid(f"NOT_AN_OBJECT:{type(result).__name__}")
    status = result.get("status")
    if status == "RUNTIME_UNSUPPORTED":
        violations = result.get("violations")
        if not isinstance(violations, list) or not violations or not all(isinstance(v, str) for v in violations):
            raise _result_invalid("RUNTIME_UNSUPPORTED_WITHOUT_VIOLATIONS")
        raise ReplayRuntimeUnsupported("NCAAB_REPLAY_RUNTIME_UNSUPPORTED", violations)
    if status == "REFIT_FAILED":
        code = result.get("code")
        if not isinstance(code, str) or not code:
            raise _result_invalid("REFIT_FAILED_WITHOUT_CODE")
        raise ReplayRuntimeUnsupported(f"REFIT_FAILED:{code}", code)
    if status != "REFIT_COMPLETED":
        raise _result_invalid(f"STATUS:{status!r}"[:120])
    if returncode != 0:
        raise _result_invalid(f"COMPLETED_WITH_EXIT:{returncode}")
    dataset_hash = result.get("dataset_hash")
    if not (isinstance(dataset_hash, str) and len(dataset_hash) == 64 and set(dataset_hash) <= _SHA256_HEX):
        raise _result_invalid("DATASET_HASH")
    for key in ("artifact_payload", "calibrator_payload", "metrics", "runtime"):
        if not isinstance(result.get(key), dict) or not result[key]:
            raise _result_invalid(key.upper())
    window = result.get("test_window")
    if not isinstance(window, list) or len(window) != 2:
        raise _result_invalid("TEST_WINDOW")
    if not isinstance(result.get("research_screen_pass"), bool):
        raise _result_invalid("RESEARCH_SCREEN_PASS")
    if profile_violations(result["runtime"]):
        raise _result_invalid("RUNTIME_PROFILE")
    return result


def _child(inputs_path: str, output_path: str) -> int:
    """Runs in the fresh process: verify the runtime first, then fit."""
    identity = runtime_identity()
    violations = profile_violations(identity)
    out = Path(output_path)

    def write(payload: Mapping[str, Any]) -> None:
        # Written whole and then renamed, so the parent never reads half a result.
        tmp = out.with_name(out.name + ".partial")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, out)

    if violations:
        write({"status": "RUNTIME_UNSUPPORTED", "violations": violations, "runtime": identity})
        return 2
    from v17.binary_candidate_lifecycle import BinaryCandidateError, train_binary_candidate

    job = pickle.loads(Path(inputs_path).read_bytes())
    try:
        fit = train_binary_candidate(job["rows"], model_family=job["model_family"],
                                     feature_names=tuple(job["feature_names"]), min_rows=job["min_rows"])
    except BinaryCandidateError as exc:
        write({"status": "REFIT_FAILED", "code": exc.code, "runtime": identity})
        return 3
    write({
        "status": "REFIT_COMPLETED",
        "dataset_hash": fit.dataset_hash,
        "artifact_payload": json.loads(json.dumps(dict(fit.artifact_payload))),
        "calibrator_payload": json.loads(json.dumps(dict(fit.calibrator_payload))),
        "metrics": asdict(fit.metrics),
        "test_window": [fit.test_start_event, fit.test_end_event],
        "research_screen_pass": fit.research_screen_pass,
        "runtime": identity,
    })
    return 0


__all__ = ["CAN_EXECUTE", "PINNED_ENV", "PROBABILITY_PUBLISHABLE", "PROFILE", "PROFILE_ID",
           "ReplayRuntimeUnsupported", "profile_violations", "refit_in_pinned_runtime", "runtime_identity"]


if __name__ == "__main__":
    raise SystemExit(_child(sys.argv[1], sys.argv[2]))
