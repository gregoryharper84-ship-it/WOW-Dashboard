from __future__ import annotations

import copy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from v17.binary_candidate_lifecycle import BinaryTrainingRow, train_binary_candidate
from v17 import ncaab_moneyline_replay as replay
from v17.ncaab_moneyline_replay import NCAABReplayInputError, _json_hash, load_frozen_inputs, verify_frozen_replay
from v17.ncaab_sportsdataverse_candidate import (
    BASE_URL, FEATURE_NAMES, FEATURE_SCHEMA_VERSION, MODEL_FAMILY,
    SOURCE_LICENSE, SOURCE_POLICY_ID,
)

SHA = "a" * 40
TRAIN_SHA = "b" * 40
CID = "e874cd6d-5ea3-4b85-a1f0-ac239e285704"
CREATED = "2026-10-01T00:00:00+00:00"
BASE = datetime(2022, 11, 7, tzinfo=timezone.utc)


def frozen(n=600):
    out = []
    for i in range(n):
        start = BASE + timedelta(hours=6 * i)
        edge = 1.0 if i % 3 else -1.0
        feats = {name: float(((i * (k + 3)) % 17) / 17.0) for k, name in enumerate(FEATURE_NAMES)}
        feats["home_recent_point_diff"] = 6.0 * edge
        feats["away_recent_point_diff"] = -2.0 * edge
        manifest = {
            "policy": SOURCE_POLICY_ID, "license": SOURCE_LICENSE,
            "source_url": f"{BASE_URL}/team_box_2026.csv", "source_sha256": "f" * 64,
            "game_id": f"{400000000 + i}", "market_features_used": False,
        }
        out.append({
            "training_row_id": f"00000000-0000-0000-0000-{i + 1:012d}",
            "sport": "NCAAB", "official_event_id": f"NCAAB:{400000000 + i}",
            "event_start_time": start.isoformat(), "feature_as_of": (start - timedelta(seconds=1)).isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION, "model_family": MODEL_FAMILY,
            "features": feats, "outcome_json": {"home_win": (edge > 0) != (i % 13 == 0)},
            "source_manifest": manifest, "source_manifest_sha256": _json_hash(manifest),
            "market_features_used": False, "can_execute": False,
            "created_at": "2026-09-30T12:00:00+00:00",
        })
    return out


def candidate_for(payloads):
    rows = [BinaryTrainingRow(p["official_event_id"], p["event_start_time"], p["feature_as_of"],
                              p["outcome_json"]["home_win"], p["features"], p["source_manifest_sha256"])
            for p in payloads]
    c = train_binary_candidate(rows, model_family=MODEL_FAMILY, feature_names=FEATURE_NAMES, min_rows=500)
    artifact = dict(c.artifact_payload)
    return {
        "candidate_id": CID, "training_code_sha": TRAIN_SHA, "created_at": CREATED, "sport": "NCAAB", "league": "NCAAB", "model_family": MODEL_FAMILY,
        "model_artifact_version": f"{MODEL_FAMILY}_{c.dataset_hash[:16]}_{TRAIN_SHA[:12]}",
        "feature_schema_version": FEATURE_SCHEMA_VERSION, "source_policy_id": SOURCE_POLICY_ID,
        "training_dataset_hash": c.dataset_hash, "artifact_checksum": _json_hash(artifact),
        "artifact_payload": artifact, "validation_metrics": asdict(c.metrics),
        "training_rows": c.metrics.train_n, "calibration_rows": c.metrics.calibration_n, "test_rows": c.metrics.test_n,
        "calibrator_payload": dict(c.calibrator_payload),
        "promoted": False, "active": False, "probability_publishable": False, "can_execute": False,
    }


@pytest.fixture(scope="module")
def base():
    rows = frozen()
    return rows, candidate_for(rows)


def codes(receipt):
    return {m["code"] for m in receipt["mismatches"]}


def test_exact_replay_reproduces_and_stays_research_only(base):
    rows, cand = base
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert r["status"] == "REPLAY_REPRODUCED", r["mismatches"]
    assert r["observed"]["dataset_hash"] == cand["training_dataset_hash"]
    assert r["observed"]["splits"] == {"train_n": 360, "calibration_n": 120, "test_n": 120}
    assert r["can_execute"] is False and r["probability_publishable"] is False
    assert r["certification"] is False and r["promotion"] is False


def test_replay_is_deterministic_and_order_independent(base):
    rows, cand = base
    a = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    b = verify_frozen_replay(cand, list(reversed(rows)), expected_candidate_id=CID, verifier_sha=SHA)
    assert a["receipt_sha256"] == b["receipt_sha256"]


def test_receipt_is_immutable(base):
    rows, cand = base
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    with pytest.raises(TypeError):
        r["status"] = "CERTIFIED"  # type: ignore[index]


def test_tampered_feature_breaks_dataset_hash(base):
    rows, cand = base
    rows = copy.deepcopy(rows)
    rows[10]["features"]["home_recent_fg_pct"] += 0.01
    assert "NCAAB_REPLAY_DATASET_HASH_MISMATCH" in codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


def test_tampered_stored_coefficients_detected(base):
    rows, cand = base
    cand = copy.deepcopy(cand)
    cand["artifact_payload"]["coefficients"][0] += 0.5
    assert "NCAAB_REPLAY_STORED_ARTIFACT_TAMPERED" in codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


def test_tampered_stored_calibrator_detected(base):
    rows, cand = base
    cand = copy.deepcopy(cand)
    cand["calibrator_payload"]["method"] = "PLATT_TIME_SPLIT_V1"
    assert "NCAAB_REPLAY_CALIBRATOR_MISMATCH" in codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


def test_non_ncaab_source_policy_manifest_rejected(base):
    rows, cand = base
    rows = copy.deepcopy(rows)
    rows[5]["source_manifest"]["policy"] = "SPORTSDATAVERSE_ESPN"
    rows[5]["source_manifest_sha256"] = _json_hash(rows[5]["source_manifest"])
    assert "NCAAB_REPLAY_SOURCE_POLICY_MISMATCH" in codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


def test_naive_event_clock_is_rejected(base):
    rows, cand = base
    rows = copy.deepcopy(rows)
    rows[3]["event_start_time"] = datetime.fromisoformat(rows[3]["event_start_time"]).replace(tzinfo=None).isoformat()
    assert "NCAAB_REPLAY_EVENT_TIME_INVALID" in codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


def test_truncated_expected_dataset_hash_is_typed_hold(base):
    rows, cand = base
    cand = dict(cand, training_dataset_hash=cand["training_dataset_hash"][:52])
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert r["status"] == "REPLAY_MISMATCH_HOLD"
    assert "NCAAB_REPLAY_EXPECTED_DATASET_HASH_INVALID" in codes(r)


@pytest.mark.parametrize("mutate,code", [
    (lambda p: p.update(feature_as_of=p["event_start_time"]), "NCAAB_REPLAY_TEMPORAL_LEAKAGE"),
    (lambda p: p.update(market_features_used=True), "NCAAB_REPLAY_MARKET_FEATURES_USED"),
    (lambda p: p.update(can_execute=True), "NCAAB_REPLAY_CAN_EXECUTE_VIOLATION"),
    (lambda p: p.update(feature_schema_version="NCAAB_DYNAMIC_TEAM_STATE_V2"), "NCAAB_REPLAY_FEATURE_SCHEMA_MISMATCH"),
    (lambda p: p["features"].update(home_moneyline_implied=0.6), "NCAAB_REPLAY_FEATURE_SET_MISMATCH"),
    (lambda p: p["features"].update(home_recent_fg_pct=float("nan")), "NCAAB_REPLAY_FEATURE_INVALID"),
    (lambda p: p["outcome_json"].update(home_win=None), "NCAAB_REPLAY_OUTCOME_INVALID"),
    (lambda p: p["source_manifest"].update(market_features_used=True), "NCAAB_REPLAY_SOURCE_MANIFEST_TAMPERED"),
    (lambda p: p.pop("source_manifest"), "NCAAB_REPLAY_SOURCE_MANIFEST_MISSING"),
    (lambda p: p.update(source_manifest={}), "NCAAB_REPLAY_SOURCE_MANIFEST_MISSING"),
    (lambda p: p.update(created_at="2026-10-02T00:00:00+00:00"), "NCAAB_REPLAY_ROW_POST_CANDIDATE"),
    (lambda p: p.pop("created_at"), "NCAAB_REPLAY_ROW_CREATED_AT_MISSING"),
    (lambda p: p.update(event_start_time="not-a-time"), "NCAAB_REPLAY_EVENT_TIME_INVALID"),
])
def test_negative_row_paths(base, mutate, code):
    rows, cand = base
    rows = copy.deepcopy(rows)
    mutate(rows[42])
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert code in codes(r) and r["status"] == "REPLAY_MISMATCH_HOLD"


@pytest.mark.parametrize("field,value,code", [
    ("license", "CC-BY-NC-4.0", "NCAAB_REPLAY_SOURCE_LICENSE_MISMATCH"),
    ("source_sha256", "f" * 63, "NCAAB_REPLAY_SOURCE_ASSET_HASH_INVALID"),
    ("source_url", "https://example.com/team_box_2026.csv", "NCAAB_REPLAY_SOURCE_URL_INVALID"),
    ("source_url", f"{BASE_URL}/team_box_2026.parquet", "NCAAB_REPLAY_SOURCE_URL_INVALID"),
    ("market_features_used", None, "NCAAB_REPLAY_MARKET_FEATURES_USED"),
])
def test_rehashed_manifest_still_checked_field_by_field(base, field, value, code):
    """A consistently re-hashed manifest is not trusted: each source field is checked."""
    rows, cand = base
    rows = copy.deepcopy(rows)
    rows[7]["source_manifest"][field] = value
    rows[7]["source_manifest_sha256"] = _json_hash(rows[7]["source_manifest"])
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert code in codes(r) and r["status"] == "REPLAY_MISMATCH_HOLD"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), None, True, "0.19"])
def test_stored_metric_must_be_a_finite_number(base, bad):
    rows, cand = base
    cand = dict(cand, validation_metrics=dict(cand["validation_metrics"], ece=bad))
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert "NCAAB_REPLAY_METRIC_INVALID" in codes(r) and r["status"] == "REPLAY_MISMATCH_HOLD"


@pytest.mark.parametrize("mutate", [
    lambda m: m.update(ece=float("nan")),          # NaN compares False with any tolerance
    lambda m: m.update(calibrated_brier=float("-inf")),
    lambda m: m.pop("calibrated_brier"),
    lambda m: m.update(ece="0.03"),
    lambda m: m.update(ece=None),
])
def test_refit_metric_must_be_present_and_finite(base, monkeypatch, mutate):
    rows, cand = base
    real = replay._refit

    def refit(*args, **kwargs):
        done = real(*args, **kwargs)
        mutate(done.metrics)
        return done

    monkeypatch.setattr(replay, "_refit", refit)
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert "NCAAB_REPLAY_METRIC_INVALID" in codes(r) and r["status"] == "REPLAY_MISMATCH_HOLD"


def test_missing_refit_split_is_a_split_mismatch_not_a_crash(base, monkeypatch):
    rows, cand = base
    real = replay._refit

    def refit(*args, **kwargs):
        done = real(*args, **kwargs)
        done.metrics.pop("test_n")
        return done

    monkeypatch.setattr(replay, "_refit", refit)
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert "NCAAB_REPLAY_SPLIT_MISMATCH" in codes(r)


def test_duplicate_game_version_rejected(base):
    rows, cand = base
    assert "NCAAB_REPLAY_DUPLICATE_EVENT" in codes(verify_frozen_replay(cand, rows + [copy.deepcopy(rows[5])], expected_candidate_id=CID, verifier_sha=SHA))


@pytest.mark.parametrize("key,value", [
    ("model_family", "NCAAB_DYNAMIC_TEAM_STATE_LOGIT_V2"), ("sport", "NCAAF"),
    ("promoted", True), ("can_execute", True), ("probability_publishable", True),
])
def test_wrong_specialist_or_governance_rejected(base, key, value):
    rows, cand = base
    r = verify_frozen_replay(dict(cand, **{key: value}), rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert r["status"] == "REPLAY_MISMATCH_HOLD"


def test_split_and_metric_mismatch(base):
    rows, cand = base
    cand = dict(cand, test_rows=5629, validation_metrics=dict(cand["validation_metrics"], ece=0.5))
    assert {"NCAAB_REPLAY_SPLIT_MISMATCH", "NCAAB_REPLAY_METRIC_MISMATCH"} <= codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


def test_insufficient_rows_is_typed_refit_failure(base):
    rows, cand = base
    assert "NCAAB_REPLAY_REFIT_FAILED" in codes(verify_frozen_replay(cand, rows[:100], expected_candidate_id=CID, verifier_sha=SHA))


@pytest.mark.parametrize("args,code", [
    (dict(verifier_sha="abc"), "NCAAB_REPLAY_VERIFIER_SHA_REQUIRED"),
    (dict(expected_candidate_id=""), "NCAAB_REPLAY_EXPECTED_CANDIDATE_ID_REQUIRED"),
    (dict(candidate={}), "NCAAB_REPLAY_CANDIDATE_MISSING"),
    (dict(frozen_rows=[]), "NCAAB_REPLAY_FROZEN_ROWS_MISSING"),
])
def test_missing_inputs_raise_typed_errors(base, args, code):
    rows, cand = base
    kw = {"candidate": cand, "frozen_rows": rows, "expected_candidate_id": CID, "verifier_sha": SHA} | args
    with pytest.raises(NCAABReplayInputError) as exc:
        verify_frozen_replay(**kw)
    assert exc.value.code == code


def test_receipt_binds_candidate_and_separates_verifier_from_training_sha(base):
    rows, cand = base
    r = verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert r["candidate_id"] == CID and r["expected_candidate_id"] == CID
    assert r["verifier_sha"] == SHA and r["candidate_training_code_sha"] == TRAIN_SHA
    assert len(r["observed"]["corpus_identity_sha256"]) == 64
    assert len(r["observed"]["calibrator_sha256"]) == 64


@pytest.mark.parametrize("change,code", [
    ({"candidate_id": None}, "NCAAB_REPLAY_CANDIDATE_ID_MISSING"),
    ({"candidate_id": "00000000-0000-0000-0000-000000000000"}, "NCAAB_REPLAY_CANDIDATE_ID_MISMATCH"),
    ({"training_code_sha": "abc123"}, "NCAAB_REPLAY_TRAINING_CODE_SHA_INVALID"),
    ({"created_at": None}, "NCAAB_REPLAY_CANDIDATE_CREATED_AT_MISSING"),
])
def test_candidate_identity_provenance_fails_closed(base, change, code):
    rows, cand = base
    r = verify_frozen_replay(dict(cand, **change), rows, expected_candidate_id=CID, verifier_sha=SHA)
    assert code in codes(r) and r["status"] == "REPLAY_MISMATCH_HOLD"


def test_leakage_uses_timezone_aware_comparison(base):
    rows, cand = base
    rows = copy.deepcopy(rows)
    # Lexically earlier than start, but 1h AFTER start once offsets are applied.
    start = datetime.fromisoformat(rows[50]["event_start_time"])
    rows[50]["feature_as_of"] = (start + timedelta(hours=1)).astimezone(timezone(timedelta(hours=-5))).isoformat()
    assert rows[50]["feature_as_of"] < rows[50]["event_start_time"]
    assert "NCAAB_REPLAY_TEMPORAL_LEAKAGE" in codes(verify_frozen_replay(cand, rows, expected_candidate_id=CID, verifier_sha=SHA))


class _Q:
    def __init__(self, data, log, page_cap):
        self.data, self.log, self.page_cap = list(data), log, page_cap
        self.gt_filters, self.lte_filters = {}, {}
        self.limit_n, self.order_field = 1000, None

    def select(self, *_):
        return self

    def eq(self, k, v):
        self.log.append(("eq", k, v))
        self.data = [d for d in self.data if d.get(k) == v]
        return self

    def gt(self, k, v):
        self.gt_filters[k] = v
        self.data = [d for d in self.data if str(d.get(k) or "") > str(v)]
        return self

    def lte(self, k, v):
        self.lte_filters[k] = v
        self.data = [d for d in self.data if str(d.get(k) or "") <= str(v)]
        return self

    def order(self, field):
        self.order_field = field
        self.data.sort(key=lambda row: str(row.get(field) or ""))
        return self

    def limit(self, value):
        self.limit_n = int(value)
        return self

    def execute(self):
        self.log.append(("page", self.order_field, self.gt_filters.get("training_row_id"), self.limit_n))
        return type("R", (), {"data": self.data[:min(self.limit_n, self.page_cap)]})()

    def __getattr__(self, name):  # any mutation or OFFSET attempt fails the test
        raise AssertionError(f"unexpected query method: {name}")


class _Client:
    def __init__(self, cands, rows, *, page_cap=1000):
        self.tables, self.log, self.page_cap = {
            "wow_d1_candidate_artifacts": cands, "wow_d1_training_rows": rows
        }, [], page_cap

    def table(self, name):
        return _Q(self.tables[name], self.log, self.page_cap)


def test_loader_is_read_only_paginates_and_round_trips(base, monkeypatch):
    rows, cand = base
    monkeypatch.setattr(replay, "PAGE_SIZE", 128)
    noise = dict(copy.deepcopy(rows[0]), sport="NCAAF", official_event_id="NCAAF:1")
    later = dict(
        copy.deepcopy(rows[-1]),
        training_row_id="ffffffff-ffff-ffff-ffff-ffffffffffff",
        official_event_id="NCAAB:499999999",
        created_at="2026-10-02T00:00:00+00:00",
    )
    client = _Client([cand], rows + [noise, later], page_cap=50)
    got_cand, got_rows, query = load_frozen_inputs(client, CID)
    assert got_cand["candidate_id"] == CID
    assert len(got_rows) == len(rows) == query["rows_returned"]
    assert query["created_at_lte"] == CREATED
    assert query["cursor_column"] == "training_row_id"
    page_calls = [entry for entry in client.log if entry[0] == "page" and entry[1] == "training_row_id"]
    assert len(page_calls) == 13  # twelve short pages plus terminal empty page
    assert page_calls[0][2] is None and page_calls[-1][2] is not None
    r = verify_frozen_replay(got_cand, got_rows, expected_candidate_id=CID, verifier_sha=SHA, source_query=query)
    assert r["status"] == "REPLAY_REPRODUCED", r["mismatches"]


def test_loader_requires_exactly_one_candidate(base):
    rows, cand = base
    with pytest.raises(NCAABReplayInputError) as exc:
        load_frozen_inputs(_Client([], rows), CID)
    assert exc.value.code == "NCAAB_REPLAY_CANDIDATE_MISSING"


def test_cli_without_credentials_is_typed_block(monkeypatch, capsys):
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SERVICE_KEY",
              "NCAAB_REPLAY_READ_ONLY_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert replay.main([CID, SHA]) == 3
    assert "NCAAB_REPLAY_READ_CREDENTIAL_UNAVAILABLE" in capsys.readouterr().out


def test_cli_rejects_privileged_credential_substitution(monkeypatch, capsys):
    monkeypatch.setenv("SUPABASE_URL", "https://validation.example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "privileged-key-must-not-fallback")
    monkeypatch.delenv("NCAAB_REPLAY_READ_ONLY_KEY", raising=False)
    assert replay.main([CID, SHA]) == 3
    assert "NCAAB_REPLAY_READ_CREDENTIAL_UNAVAILABLE" in capsys.readouterr().out


def test_cli_typed_failure_on_missing_candidate(monkeypatch, capsys):
    monkeypatch.setenv("SUPABASE_URL", "https://validation.example.supabase.co")
    monkeypatch.setenv("NCAAB_REPLAY_READ_ONLY_KEY", "dedicated-select-only-test-key")
    import supabase
    monkeypatch.setattr(supabase, "create_client", lambda *_: _Client([], []))
    assert replay.main([CID, SHA]) == 3
    assert "NCAAB_REPLAY_CANDIDATE_MISSING" in capsys.readouterr().out


class _EvidenceQuery:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.rows = list(db.tables.get(table, []))
        self.payload = None
        self.order_field = None
        self.limit_n = None

    def select(self, *_a, **_k):
        return self

    def eq(self, key, value):
        self.rows = [row for row in self.rows if row.get(key) == value]
        return self

    def lte(self, key, value):
        self.rows = [row for row in self.rows if str(row.get(key) or "") <= str(value)]
        return self

    def gt(self, key, value):
        self.rows = [row for row in self.rows if str(row.get(key) or "") > str(value)]
        return self

    def order(self, field, *args):
        self.order_field = field
        return self

    def limit(self, value):
        self.limit_n = int(value)
        return self

    def insert(self, payload):
        self.payload = payload
        return self

    def execute(self):
        if self.payload is not None:
            self.db.inserted.append(self.payload)
            return SimpleNamespace(data=[{**self.payload, "receipt_id": "receipt-1"}])
        rows = list(self.rows)
        if self.order_field:
            rows.sort(key=lambda row: str(row.get(self.order_field) or ""))
        if self.limit_n is not None:
            rows = rows[:self.limit_n]
        return SimpleNamespace(data=rows)


class _EvidenceDB:
    def __init__(self, candidate, rows):
        self.tables = {
            "wow_d1_candidate_artifacts": [candidate],
            "wow_d1_training_rows": list(rows),
            "wow_d1_certification_evidence_receipts": [],
        }
        self.inserted = []

    def table(self, name):
        return _EvidenceQuery(self, name)


def _pinned_candidate(rows, cand):
    """Expected identity from a fit in the pinned runtime, as certification requires."""
    from v17.ncaab_replay_runtime import refit_in_pinned_runtime

    training = [BinaryTrainingRow(p["official_event_id"], p["event_start_time"], p["feature_as_of"],
                                  p["outcome_json"]["home_win"], p["features"], p["source_manifest_sha256"])
                for p in rows]
    done = refit_in_pinned_runtime(training, model_family=MODEL_FAMILY, feature_names=FEATURE_NAMES)
    return dict(cand, training_dataset_hash=done["dataset_hash"], artifact_checksum=_json_hash(done["artifact_payload"]),
                artifact_payload=done["artifact_payload"], calibrator_payload=done["calibrator_payload"],
                validation_metrics=done["metrics"])


def _runtime_pinnable():
    from v17.ncaab_replay_runtime import ReplayRuntimeUnsupported, refit_in_pinned_runtime

    try:
        refit_in_pinned_runtime([], model_family=MODEL_FAMILY, feature_names=FEATURE_NAMES)
    except ReplayRuntimeUnsupported as exc:
        return exc.code != "NCAAB_REPLAY_RUNTIME_UNSUPPORTED"
    return True


def test_certification_adapter_holds_on_unpinned_runtime(base, monkeypatch):
    """Where the pinned runtime cannot be established, certification holds; it never falls back."""
    from v17 import ncaab_replay_runtime as runtime

    rows, cand = base
    monkeypatch.setattr(runtime, "PROFILE", dict(runtime.PROFILE, numpy="0.0.0"))
    monkeypatch.setattr(runtime, "profile_violations",
                        lambda identity, profile=None: ["NUMPY:forced-for-test"])
    db = _EvidenceDB(cand, rows)
    result = replay.verify_ncaab_candidate_certification_evidence(db, CID)
    assert result["replay_status"] == "FAIL"
    assert result["canonical_replay_status"] == "REPLAY_MISMATCH_HOLD"
    assert "NCAAB_REPLAY_ARTIFACT_CHECKSUM_MISMATCH" not in result["blockers"]
    assert result["can_execute"] is False and result["probability_publishable"] is False


def test_canonical_certification_adapter_reproduces_and_persists(base):
    rows, cand = base
    if not _runtime_pinnable():
        db = _EvidenceDB(cand, rows)
        result = replay.verify_ncaab_candidate_certification_evidence(db, CID)
        assert "NCAAB_REPLAY_RUNTIME_UNSUPPORTED" in result["blockers"], result
        assert result["replay_status"] == "FAIL"
        return
    cand = _pinned_candidate(rows, cand)
    db = _EvidenceDB(cand, rows)
    result = replay.verify_ncaab_candidate_certification_evidence(db, CID)
    assert result["canonical_replay_status"] == "REPLAY_REPRODUCED", result
    assert result["replay_status"] == "PASS"
    assert result["source_review_status"] == "FAIL"
    assert result["status"] == "CERTIFICATION_EVIDENCE_FAILED"
    assert "SOURCE_REVIEW_REQUIRED" in result["blockers"]
    assert len(result["replay_receipt_sha256"]) == 64
    assert result["can_execute"] is False and result["probability_publishable"] is False
    assert db.inserted and db.inserted[-1]["replay_status"] == "PASS"
    assert db.inserted[-1]["can_execute"] is False


def test_cli_typed_failure_on_provider_read_error(monkeypatch, capsys):
    monkeypatch.setenv("SUPABASE_URL", "https://validation.example.supabase.co")
    monkeypatch.setenv("NCAAB_REPLAY_READ_ONLY_KEY", "dedicated-select-only-test-key")
    import supabase
    monkeypatch.setattr(supabase, "create_client", lambda *_: (_ for _ in ()).throw(RuntimeError("sensitive-token")))
    assert replay.main([CID, SHA]) == 3
    output = capsys.readouterr().out
    assert "NCAAB_REPLAY_SOURCE_READ_FAILED" in output
    assert "sensitive-token" not in output
