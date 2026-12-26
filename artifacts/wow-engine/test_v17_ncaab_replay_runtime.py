"""Pinned numerical runtime for NCAAB certification replays (#1391).

Cross-runtime rule: a fit is accepted only from the pinned profile, and the
parent's own BLAS settings never leak into the pinned child.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from v17 import ncaab_replay_runtime as runtime
from v17.binary_candidate_lifecycle import BinaryTrainingRow
from v17.ncaab_replay_runtime import PINNED_ENV, PROFILE, ReplayRuntimeUnsupported, profile_violations

import test_v17_ncaab_moneyline_replay as v1fx


def pinned_identity(**changes):
    identity = {
        "python": "3.11.11", "numpy": PROFILE["numpy"], "scipy": PROFILE["scipy"],
        "scikit_learn": PROFILE["scikit_learn"],
        "threadpools": [
            {"internal_api": "openblas", "user_api": "blas", "architecture": "Haswell", "num_threads": 1},
            {"internal_api": "openmp", "user_api": "openmp", "architecture": None, "num_threads": 1},
        ],
        "env": dict(PINNED_ENV),
    }
    identity.update(changes)
    return identity


def test_pinned_identity_has_no_violations():
    assert profile_violations(pinned_identity()) == []


@pytest.mark.parametrize("changes,issue", [
    ({"python": "3.12.1"}, "PYTHON:3.12.1"),
    ({"numpy": "2.3.0"}, "NUMPY:2.3.0"),
    ({"scipy": "1.16.0"}, "SCIPY:1.16.0"),
    ({"scikit_learn": "1.8.0"}, "SCIKIT_LEARN:1.8.0"),
    ({"env": dict(PINNED_ENV, OPENBLAS_CORETYPE="SkylakeX")}, "ENV:OPENBLAS_CORETYPE"),
    ({"env": {}}, "ENV:OPENBLAS_NUM_THREADS"),
    ({"threadpools": [{"internal_api": "openblas", "user_api": "blas", "architecture": "SkylakeX", "num_threads": 1}]},
     "BLAS_ARCHITECTURE:SkylakeX"),
    ({"threadpools": [{"internal_api": "openblas", "user_api": "blas", "architecture": "Haswell", "num_threads": 2}]},
     "THREADS:openblas=2"),
    ({"threadpools": [{"internal_api": "mkl", "user_api": "blas", "architecture": "Haswell", "num_threads": 1}]},
     "BLAS_LIBRARY:mkl"),
    ({"threadpools": []}, "BLAS:NONE"),
])
def test_every_runtime_difference_is_a_violation(changes, issue):
    assert issue in profile_violations(pinned_identity(**changes))


def test_child_refuses_to_fit_on_unpinned_runtime(tmp_path, monkeypatch):
    """The SkylakeX kernel gave a different NCAAB artifact; the child must not fit there."""
    monkeypatch.setattr(runtime, "runtime_identity", lambda: pinned_identity(threadpools=[
        {"internal_api": "openblas", "user_api": "blas", "architecture": "SkylakeX", "num_threads": 1}]))
    import v17.binary_candidate_lifecycle as lifecycle

    def must_not_fit(*_a, **_k):
        raise AssertionError("fit attempted on an unpinned runtime")

    monkeypatch.setattr(lifecycle, "train_binary_candidate", must_not_fit)
    out = tmp_path / "out.json"
    assert runtime._child(str(tmp_path / "unused.pickle"), str(out)) == 2
    result = json.loads(out.read_text())
    assert result["status"] == "RUNTIME_UNSUPPORTED"
    assert "BLAS_ARCHITECTURE:SkylakeX" in result["violations"]


def _fake_run(result=None, raises=None, seen=None, raw=None, returncode=0):
    def run(cmd, **kwargs):
        if seen is not None:
            seen.update(kwargs.get("env") or {})
        if raises is not None:
            raise raises
        if raw is not None:
            Path(cmd[-1]).write_bytes(raw if isinstance(raw, bytes) else raw.encode())
        elif result is not None:
            Path(cmd[-1]).write_text(json.dumps(result))
        return subprocess.CompletedProcess(cmd, returncode, "", "")
    return run


def completed(**changes):
    """A well-formed REFIT_COMPLETED result from a pinned child."""
    result = {
        "status": "REFIT_COMPLETED", "dataset_hash": "a" * 64,
        "artifact_payload": {"intercept": 0.1}, "calibrator_payload": {"method": "IDENTITY_RAW_PROBABILITY_V1"},
        "metrics": {"train_n": 1, "calibration_n": 1, "test_n": 1, "calibrated_brier": 0.2, "ece": 0.01},
        "test_window": ["NCAAB:1", "NCAAB:2"], "research_screen_pass": False, "runtime": pinned_identity(),
    }
    result.update(changes)
    return result


@pytest.mark.parametrize("fake,code", [
    (_fake_run(raises=subprocess.TimeoutExpired("python", 1)), "NCAAB_REPLAY_RUNTIME_TIMEOUT"),
    (_fake_run(raises=FileNotFoundError("python")), "NCAAB_REPLAY_RUNTIME_START_FAILED"),
    (_fake_run(), "NCAAB_REPLAY_RUNTIME_NO_RESULT"),
    (_fake_run({"status": "RUNTIME_UNSUPPORTED", "violations": ["NUMPY:2.3.0"]}), "NCAAB_REPLAY_RUNTIME_UNSUPPORTED"),
    (_fake_run({"status": "REFIT_FAILED", "code": "BINARY_CANDIDATE_INSUFFICIENT_ROWS"}),
     "REFIT_FAILED:BINARY_CANDIDATE_INSUFFICIENT_ROWS"),
    (_fake_run({"status": "SOMETHING_ELSE"}), "NCAAB_REPLAY_RUNTIME_RESULT_INVALID"),
])
def test_parent_raises_typed_codes(monkeypatch, fake, code):
    monkeypatch.setattr(runtime.subprocess, "run", fake)
    with pytest.raises(ReplayRuntimeUnsupported) as err:
        runtime.refit_in_pinned_runtime([], model_family="X", feature_names=())
    assert err.value.code == code


def test_parent_rechecks_the_runtime_the_child_reports(monkeypatch):
    """A completed fit from a non-pinned kernel is rejected by the parent too."""
    unpinned = pinned_identity(threadpools=[
        {"internal_api": "openblas", "user_api": "blas", "architecture": "SkylakeX", "num_threads": 1}])
    monkeypatch.setattr(runtime.subprocess, "run", _fake_run(completed(runtime=unpinned)))
    with pytest.raises(ReplayRuntimeUnsupported) as err:
        runtime.refit_in_pinned_runtime([], model_family="X", feature_names=())
    assert (err.value.code, err.value.detail) == ("NCAAB_REPLAY_RUNTIME_RESULT_INVALID", "RUNTIME_PROFILE")


def test_well_formed_completed_result_is_accepted(monkeypatch):
    monkeypatch.setattr(runtime.subprocess, "run", _fake_run(completed()))
    assert runtime.refit_in_pinned_runtime([], model_family="X", feature_names=())["dataset_hash"] == "a" * 64


_full = json.dumps(completed())


@pytest.mark.parametrize("fake", [
    _fake_run(raw="{not json"),
    _fake_run(raw=_full[: len(_full) // 2]),          # truncated output
    _fake_run(raw=""),
    _fake_run(raw=b"\xff\xfe\x00garbage"),             # not UTF-8
    _fake_run(raw="[1, 2, 3]"),
    _fake_run(raw="null"),
    _fake_run(completed(dataset_hash="xyz")),
    _fake_run(completed(dataset_hash="A" * 64)),
    _fake_run(completed(artifact_payload=None)),
    _fake_run(completed(artifact_payload={})),
    _fake_run(completed(calibrator_payload=[1])),
    _fake_run(completed(metrics="0.2")),
    _fake_run(completed(runtime=None)),
    _fake_run(completed(test_window=["NCAAB:1"])),
    _fake_run(completed(research_screen_pass="no")),
    _fake_run(completed(), returncode=1),             # completed result but the child failed
    _fake_run({"status": "RUNTIME_UNSUPPORTED"}),       # no violations given
    _fake_run({"status": "RUNTIME_UNSUPPORTED", "violations": [1]}),
    _fake_run({"status": "REFIT_FAILED"}),              # no code given
    _fake_run({"status": None}),
])
def test_malformed_or_truncated_child_output_is_result_invalid(monkeypatch, fake):
    monkeypatch.setattr(runtime.subprocess, "run", fake)
    with pytest.raises(ReplayRuntimeUnsupported) as err:
        runtime.refit_in_pinned_runtime([], model_family="X", feature_names=())
    assert err.value.code == "NCAAB_REPLAY_RUNTIME_RESULT_INVALID", err.value.detail


def test_child_writes_its_result_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "runtime_identity", lambda: pinned_identity(python="3.12.0"))
    out = tmp_path / "out.json"
    assert runtime._child(str(tmp_path / "unused.pickle"), str(out)) == 2
    assert json.loads(out.read_text())["status"] == "RUNTIME_UNSUPPORTED"
    assert not (tmp_path / "out.json.partial").exists()


def test_v1_verifier_turns_malformed_runtime_output_into_a_typed_hold(monkeypatch):
    rows = v1fx.frozen()
    cand = v1fx.candidate_for(rows)
    monkeypatch.setattr(runtime.subprocess, "run", _fake_run(raw='{"status": "REFIT_COMPL'))
    r = v1fx.verify_frozen_replay(cand, rows, expected_candidate_id=v1fx.CID, verifier_sha=v1fx.SHA, pinned_runtime=True)
    assert r["status"] == "REPLAY_MISMATCH_HOLD"
    assert "NCAAB_REPLAY_RUNTIME_RESULT_INVALID" in {m["code"] for m in r["mismatches"]}


def test_parent_environment_does_not_leak_into_child(monkeypatch):
    seen: dict[str, str] = {}
    monkeypatch.setenv("OPENBLAS_CORETYPE", "SkylakeX")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "8")
    monkeypatch.setenv("OMP_NUM_THREADS", "8")
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    monkeypatch.setattr(runtime.subprocess, "run", _fake_run({"status": "SOMETHING_ELSE"}, seen=seen))
    with pytest.raises(ReplayRuntimeUnsupported):
        runtime.refit_in_pinned_runtime([], model_family="X", feature_names=())
    for key, value in PINNED_ENV.items():
        assert seen[key] == value
    assert seen["PYTHONPATH"] == str(runtime.ENGINE_DIR)


def _training_rows():
    return [BinaryTrainingRow(p["official_event_id"], p["event_start_time"], p["feature_as_of"],
                              p["outcome_json"]["home_win"], p["features"], p["source_manifest_sha256"])
            for p in v1fx.frozen()]


def test_real_pinned_refit_is_identical_whatever_the_parent_kernel(monkeypatch):
    """Cross-runtime regression: the parent's BLAS settings cannot change the pinned result."""
    rows = _training_rows()
    try:
        first = runtime.refit_in_pinned_runtime(rows, model_family=v1fx.MODEL_FAMILY, feature_names=v1fx.FEATURE_NAMES)
    except ReplayRuntimeUnsupported as exc:
        # Library versions differ from the profile here: the only acceptable outcome is the typed hold.
        assert exc.code == "NCAAB_REPLAY_RUNTIME_UNSUPPORTED", exc.code
        return
    monkeypatch.setenv("OPENBLAS_CORETYPE", "Prescott")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "2")
    second = runtime.refit_in_pinned_runtime(rows, model_family=v1fx.MODEL_FAMILY, feature_names=v1fx.FEATURE_NAMES)
    assert profile_violations(first["runtime"]) == []
    for key in ("dataset_hash", "artifact_payload", "calibrator_payload", "metrics", "test_window"):
        assert first[key] == second[key], key
