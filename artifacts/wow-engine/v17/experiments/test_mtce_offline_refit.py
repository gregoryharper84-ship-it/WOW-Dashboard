"""Synthetic integration tests; never empirical sports evidence."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

from v17.experiments.mtce_offline_refit import run_experiment


def export(n=100):
    d = "a" * 64
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        start = now + timedelta(days=i)
        rows.append(dict(source_prediction_id=str(i), official_event_id=str(i),
                         canonical_thesis_id=str(i), cohort_key="frozen",
                         probability_source="calibrated_probability",
                         probability=0.65, outcome_target=i % 2,
                         model_timestamp=(start-timedelta(hours=1)).isoformat(),
                         feature_available_at=(start-timedelta(hours=2)).isoformat(),
                         event_start_time=start.isoformat(),
                         official_event_start_time=start.isoformat(),
                         settlement_timestamp=(start+timedelta(hours=3)).isoformat(),
                         model_artifact_sha256=d, calibrator_sha256=d,
                         feature_snapshot_sha256=d, source_snapshot_sha256=d,
                         settlement_receipt_sha256=d, source_rights_verified=True,
                         can_execute=False))
    return dict(export_as_of=(now+timedelta(days=n+1)).isoformat(), rows=rows,
                proposal=dict(proposal_id="p", target_key="frozen",
                              proposal_type="RECALIBRATION_CHALLENGER",
                              authority="ADVISORY_ONLY", can_execute=False,
                              automatic_promotion=False, automatic_certification=False,
                              probability_publishable=False, shadow_required=True,
                              requested_lifecycle_state="CANDIDATE"))


def invoke(payload, path):
    data = json.dumps(payload, sort_keys=True).encode()
    return run_experiment(data, hashlib.sha256(data).hexdigest(), "b"*40, path)


def test_actual_refit_and_repeat_readback(tmp_path):
    a = invoke(export(), tmp_path)
    b = invoke(export(), tmp_path)
    assert a["status"] == "CANDIDATE_DIAGNOSTIC_FITTED"
    assert a["persistence"] == "WRITTEN" and b["persistence"] == "REUSED"
    assert a["receipt_sha256"] == b["receipt_sha256"]
    assert a["candidate"]["fit_event_n"] >= 50
    assert a["candidate"]["prospective_holdout_required"] is True
    assert a["can_execute"] is False and a["automatic_promotion"] is False
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_no_fit_on_insufficient_sample(tmp_path):
    result = invoke(export(10), tmp_path)
    assert result["blocker"] == "REFIT_EVENT_SAMPLE_INSUFFICIENT"
    assert not list(tmp_path.iterdir())


def test_reject_mixed_artifacts_and_conflicting_clocks(tmp_path):
    a = export()
    a["rows"][1]["calibrator_sha256"] = "c"*64
    assert invoke(a, tmp_path)["status"] == "BLOCKED"
    b = export()
    b["rows"][1]["official_event_start_time"] = b["rows"][0]["event_start_time"]
    assert invoke(b, tmp_path)["status"] == "BLOCKED"


def test_reject_duplicate_and_missing_rights(tmp_path):
    a = export()
    a["rows"][1]["canonical_thesis_id"] = a["rows"][0]["canonical_thesis_id"]
    assert invoke(a, tmp_path)["status"] == "BLOCKED"
    b = export()
    b["rows"][1]["source_rights_verified"] = False
    assert invoke(b, tmp_path)["status"] == "BLOCKED"


def test_integrity_and_conflicting_receipt(tmp_path):
    assert run_experiment(b"{}", "a"*64, "b"*40, tmp_path)["blocker"] == "EXPORT_INTEGRITY_INVALID"
    a = invoke(export(), tmp_path)
    path = tmp_path / (a["receipt_id"] + ".json")
    path.write_text("corrupt")
    assert invoke(export(), tmp_path)["blocker"] == "RECEIPT_PERSISTENCE_FAILED"
    assert path.read_text() == "corrupt"


def test_repeat_does_not_call_native_fitter(tmp_path, monkeypatch):
    import v17.experiments.mtce_offline_refit as module
    first = invoke(export(), tmp_path)
    assert first["status"] == "CANDIDATE_DIAGNOSTIC_FITTED"
    def forbidden(*args, **kwargs):
        raise AssertionError("refit repeated")
    monkeypatch.setattr(module, "build_recalibration_candidate", forbidden)
    second = invoke(export(), tmp_path)
    assert second["persistence"] == "REUSED"
    assert first["receipt_sha256"] == second["receipt_sha256"]


def test_local_lock_rejects_overlapping_run(tmp_path):
    import fcntl
    import os
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert invoke(export(), tmp_path)["blocker"] == "REFIT_LOCAL_WORKER_BUSY"
        assert not list(tmp_path.iterdir())
    finally:
        os.close(fd)


def test_cache_candidate_authority_tamper_fails_closed(tmp_path):
    a = invoke(export(), tmp_path)
    path = tmp_path / (a["receipt_id"] + ".json")
    payload = json.loads(path.read_bytes())
    payload["candidate"]["automatic_promotion"] = True
    path.write_text(json.dumps(payload))
    assert invoke(export(), tmp_path)["blocker"] == "RECEIPT_PERSISTENCE_FAILED"


def test_different_export_is_not_reused(tmp_path):
    a = invoke(export(), tmp_path)
    b = export()
    b["rows"][0]["probability"] = .7
    other = invoke(b, tmp_path)
    assert a["receipt_id"] != other["receipt_id"]
    assert other["persistence"] == "WRITTEN"
