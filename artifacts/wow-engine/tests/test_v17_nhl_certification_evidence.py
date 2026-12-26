"""NHL-specific candidate certification evidence — Fix C contract tests."""
from __future__ import annotations

from copy import deepcopy

from v17.candidate_certification_evidence import _hash
from v17 import nhl_certification_evidence as nhl


FEATURE_NAMES = (
    "elo_delta",
    "win_pct_l10_delta",
    "goal_diff_l10_delta",
    "goals_for_l10_delta",
    "goals_against_l10_delta",
    "season_win_pct_delta",
    "rest_days_delta",
    "home_back_to_back",
    "away_back_to_back",
    "neutral_site",
)


def _manifest() -> dict:
    return {
        "source": nhl.SOURCE_ID,
        "policy": nhl.SOURCE_POLICY,
        "market_features_used": False,
        "outcome_space": "HOME_AWAY_INCLUDING_OT_SO",
    }


def _row(*, event_id: str = "NHL:2023020001") -> dict:
    manifest = _manifest()
    return {
        "training_row_id": event_id,
        "created_at": "2026-01-01T00:00:00+00:00",
        "official_event_id": event_id,
        "event_start_time": "2026-01-02T00:00:00+00:00",
        "feature_as_of": "2026-01-01T23:59:00+00:00",
        "features": {name: 0.1 for name in FEATURE_NAMES},
        "outcome_json": {"positive_outcome": True},
        "source_manifest": manifest,
        "source_manifest_sha256": _hash(manifest),
        "market_features_used": False,
        "can_execute": False,
    }


def _candidate(**overrides) -> dict:
    row = {
        "candidate_id": "nhl-cand-1",
        "created_at": "2026-02-01T00:00:00+00:00",
        "sport": "NHL",
        "league": "NHL",
        "model_family": nhl.MODEL_FAMILY,
        "model_artifact_version": nhl.expected_model_artifact_version("a" * 64, "b" * 40),
        "feature_schema_version": nhl.FEATURE_SCHEMA,
        "source_policy_id": nhl.SOURCE_POLICY,
        "training_dataset_hash": "c" * 64,
        "training_code_sha": "d" * 40,
        "artifact_checksum": "e" * 64,
        "artifact_payload": {"feature_names": list(FEATURE_NAMES)},
        "calibrator_payload": {
            "method": "EMPIRICAL_WILSON_BINS_V1",
            "bins": [{"raw_mean": 0.5, "calibrated_probability": 0.5, "wilson_lower": 0.4, "wilson_upper": 0.6}],
            "training_n": 1226,
            "selection_version": "FORWARD_CALIBRATION_SELECTION_V2",
        },
        "validation_metrics": {},
        "training_rows": nhl.REQUIRED_TRAINING_ROWS,
        "calibration_rows": nhl.REQUIRED_CALIBRATION_ROWS,
        "test_rows": nhl.REQUIRED_TEST_ROWS,
        "research_screen_pass": True,
        "source_review_status": "REQUIRED",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }
    row.update(overrides)
    return row


class _Query:
    def __init__(self, db, name):
        self.db = db
        self.name = name
        self.filters: list[tuple[str, object]] = []
        self._limit = None
        self.mode = "select"
        self.payload = None

    def select(self, *_):
        self.mode = "select"
        return self

    def eq(self, key, value):
        self.filters.append(("eq", key, value))
        return self

    def lte(self, key, value):
        self.filters.append(("lte", key, value))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def range(self, *_args, **_kwargs):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def insert(self, payload):
        self.mode = "insert"
        self.payload = dict(payload)
        return self

    def execute(self):
        if self.mode == "insert":
            self.db.writes.append(self.payload)
            row = dict(self.payload)
            row.setdefault("receipt_id", f"receipt-{len(self.db.writes)}")
            self.db.tables.setdefault(self.name, []).append(row)
            return type("R", (), {"data": [row]})()
        rows = [dict(r) for r in self.db.tables.get(self.name, [])]
        for op, key, value in self.filters:
            if op == "eq":
                rows = [r for r in rows if r.get(key) == value]
            elif op == "lte":
                rows = [r for r in rows if str(r.get(key) or "") <= str(value)]
        if self._limit is not None:
            rows = rows[: self._limit]
        return type("R", (), {"data": rows})()


class _Database:
    def __init__(self, *, candidates=None, training_rows=None):
        self.tables = {
            "wow_d1_candidate_artifacts": list(candidates or []),
            "wow_d1_training_rows": list(training_rows or []),
            "wow_d1_certification_evidence_receipts": [],
        }
        self.writes: list[dict] = []

    def table(self, name):
        return _Query(self, name)


def test_research_verifier_never_authorizes_execution_or_publication():
    assert nhl.CAN_EXECUTE is False
    assert nhl.PROBABILITY_PUBLISHABLE is False
    assert nhl.REQUIRED_TRAINING_ROWS == 3676
    assert nhl.REQUIRED_CALIBRATION_ROWS == 1226
    assert nhl.REQUIRED_TEST_ROWS == 1226
    assert nhl.REQUIRED_TRAINING_ROWS + nhl.REQUIRED_CALIBRATION_ROWS + nhl.REQUIRED_TEST_ROWS == 6128


def test_absent_candidate_blocks_without_receipt_write():
    db = _Database(candidates=[])
    result = nhl.verify_nhl_candidate_certification_evidence(db, "absent")
    assert result["status"] == "CERTIFICATION_EVIDENCE_BLOCKED"
    assert result["code"] == "CANDIDATE_ARTIFACT_NOT_FOUND"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert db.writes == []


def test_wrong_family_is_unsupported_contract():
    db = _Database(candidates=[_candidate(model_family="OTHER_FAMILY")])
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-cand-1")
    assert result["status"] == "CERTIFICATION_EVIDENCE_FAILED"
    assert "CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED" in result["blockers"]
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_split_must_be_3676_1226_1226_for_historical_target():
    db = _Database(candidates=[_candidate(training_rows=3000, calibration_rows=1000, test_rows=1000)])
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-cand-1")
    assert "NHL_HISTORICAL_TARGET_SPLIT_MISMATCH" in result["blockers"]
    assert result["probability_publishable"] is False


def test_identity_calibrator_forbidden_for_certification_evidence_pass():
    db = _Database(
        candidates=[
            _candidate(
                calibrator_payload={"method": nhl.IDENTITY_CALIBRATION_METHOD, "bins": []},
                source_review_status="PASS",
            )
        ]
    )
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-cand-1")
    assert "NHL_IDENTITY_CALIBRATOR_FORBIDDEN" in result["blockers"]
    assert result["status"] != "CERTIFICATION_EVIDENCE_PASS"
    assert result["probability_publishable"] is False


def test_source_review_required_blocks_overall_pass_without_minting_review():
    db = _Database(candidates=[_candidate(source_review_status="REQUIRED")])
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-cand-1")
    assert "SOURCE_REVIEW_REQUIRED" in result["blockers"]
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_validated_row_rejects_temporal_leakage_and_bad_outcome():
    leak = _row()
    leak["feature_as_of"] = leak["event_start_time"]
    value, blockers = nhl._validated_row(leak, FEATURE_NAMES)
    assert value is None
    assert "BINARY_TEMPORAL_LEAKAGE" in blockers

    bad = _row()
    bad["outcome_json"] = {"positive_outcome": "yes"}
    value, blockers = nhl._validated_row(bad, FEATURE_NAMES)
    assert value is None
    assert "TRAINING_ROW_SHAPE_INVALID" in blockers


def test_validated_row_reads_persisted_positive_outcome_not_home_win():
    row = _row()
    row["outcome_json"] = {"positive_outcome": False}
    value, blockers = nhl._validated_row(row, FEATURE_NAMES)
    assert blockers == []
    assert value is not None
    assert value.positive_outcome is False

    home_only = _row()
    home_only["outcome_json"] = {"home_win": True}
    value, blockers = nhl._validated_row(home_only, FEATURE_NAMES)
    assert value is None
    assert "TRAINING_ROW_SHAPE_INVALID" in blockers


def test_artifact_version_matches_nhl_candidate_record_convention():
    dataset = "5528ab8891df79fdea3b94982525158e2110ed697715dacef4e67ff76309728b"
    code = "372bef19a04a1c053ad6ab3f649bdbcaf62c10b3"
    assert (
        nhl.expected_model_artifact_version(dataset, code)
        == "NHL_RS_LOGISTIC_V1-5528ab8891df79fd-372bef19a04a"
    )
    from nhl_candidate_pipeline import candidate_record
    from v17.binary_candidate_lifecycle import BinaryCandidate, BinaryCandidateMetrics

    metrics = BinaryCandidateMetrics(
        train_n=3676,
        calibration_n=1226,
        test_n=1226,
        raw_brier=0.2,
        calibrated_brier=0.2,
        baseline_brier=0.25,
        raw_log_loss=0.5,
        calibrated_log_loss=0.5,
        baseline_log_loss=0.7,
        ece=0.01,
    )
    candidate = BinaryCandidate(
        model_family=nhl.MODEL_FAMILY,
        feature_names=FEATURE_NAMES,
        artifact_payload={"feature_names": list(FEATURE_NAMES)},
        calibrator_payload={"method": "EMPIRICAL_WILSON_BINS_V1"},
        metrics=metrics,
        dataset_hash=dataset,
        calibration_start_event="a",
        calibration_end_event="b",
        test_start_event="c",
        test_end_event="d",
        research_screen_pass=True,
    )
    record = candidate_record(candidate, training_code_sha=code)
    assert record["model_artifact_version"] == nhl.expected_model_artifact_version(dataset, code)


def test_dispatch_reuses_nhl_verifier(monkeypatch):
    from v17 import candidate_certification_evidence as entry

    expected = {
        "status": "CERTIFICATION_EVIDENCE_FAILED",
        "can_execute": False,
        "probability_publishable": False,
    }
    monkeypatch.setattr(
        nhl,
        "verify_nhl_candidate_certification_evidence",
        lambda db, candidate_id: expected,
    )
    db = _Database(
        candidates=[
            {
                "candidate_id": "candidate-id",
                "sport": "NHL",
                "model_family": "NHL_REGULAR_SEASON_LOGISTIC_V1",
            }
        ]
    )
    assert entry.verify_candidate_certification_evidence(db, "candidate-id") == expected


def test_generic_path_still_rejects_non_nhl_unsupported_family():
    from v17 import candidate_certification_evidence as entry

    db = _Database(
        candidates=[
            {
                "sport": "NBA",
                "model_family": "SOMETHING_ELSE",
                "source_policy_id": "X",
                "research_screen_pass": True,
                "lifecycle_state": "CANDIDATE",
                "can_execute": False,
                "promoted": False,
                "active": False,
                "automatic_certification": False,
                "automatic_promotion": False,
                "probability_publishable": False,
                "candidate_id": "x",
                "created_at": "2026-01-01T00:00:00+00:00",
                "league": "NBA",
                "feature_schema_version": "F",
                "training_dataset_hash": "a" * 64,
                "artifact_checksum": "b" * 64,
                "model_artifact_version": "v",
                "training_code_sha": "c" * 40,
                "artifact_payload": {"feature_names": ["x"]},
                "calibrator_payload": {},
                "validation_metrics": {},
                "training_rows": 0,
                "calibration_rows": 0,
                "test_rows": 0,
            }
        ]
    )
    result = entry.verify_candidate_certification_evidence(db, "x")
    assert "CANDIDATE_REPLAY_CONTRACT_UNSUPPORTED" in result["blockers"]


def _patch_small_split(monkeypatch) -> tuple[int, int, int]:
    """Use a compact chronological split so Wilson replay tests stay unit-sized."""
    train_n, cal_n, test_n = 240, 80, 80
    monkeypatch.setattr(nhl, "REQUIRED_TRAINING_ROWS", train_n)
    monkeypatch.setattr(nhl, "REQUIRED_CALIBRATION_ROWS", cal_n)
    monkeypatch.setattr(nhl, "REQUIRED_TEST_ROWS", test_n)
    monkeypatch.setattr(nhl, "REQUIRED_CORPUS_ROWS", train_n + cal_n + test_n)
    return train_n, cal_n, test_n


def _ready_source(monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        nhl,
        "source_readiness",
        lambda _source_id: SimpleNamespace(ready_for_candidate_training=True, blockers=()),
    )


def _wilson_bound_corpus(n: int = 400) -> tuple[list[dict], dict]:
    """Build a real fitted candidate package with a #2810 Wilson bound calibrator."""
    from dataclasses import asdict, replace
    from datetime import datetime, timedelta, timezone

    import numpy as np
    from nhl_candidate_pipeline import FEATURE_NAMES as PIPE_FEATURES
    from v17.binary_candidate_lifecycle import BinaryTrainingRow, train_binary_candidate
    from v17.nhl_bound_calibrator import build_nhl_certification_bound_calibrator

    assert tuple(PIPE_FEATURES) == FEATURE_NAMES
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    training_rows: list[dict] = []
    binary_rows: list[BinaryTrainingRow] = []
    for i in range(n):
        start = base + timedelta(hours=i)
        # Strong separable signal so the bound calibrator remains non-identity.
        elo = float((i % 17) - 8)
        positive = elo > 0 if i % 11 != 0 else i % 2 == 0
        features = {name: 0.0 for name in FEATURE_NAMES}
        features["elo_delta"] = elo
        features["season_win_pct_delta"] = elo / 10.0
        features["neutral_site"] = 0.0
        manifest = _manifest()
        event_id = f"NHL:TEST-{i:04d}"
        training_rows.append(
            {
                "training_row_id": f"tr-{i:04d}",
                "created_at": "2026-01-01T00:00:00+00:00",
                "sport": "NHL",
                "league": "NHL",
                "model_family": nhl.MODEL_FAMILY,
                "feature_schema_version": nhl.FEATURE_SCHEMA,
                "official_event_id": event_id,
                "event_start_time": start.isoformat(),
                "feature_as_of": (start - timedelta(seconds=1)).isoformat(),
                "features": features,
                "outcome_json": {"positive_outcome": positive},
                "source_manifest": manifest,
                "source_manifest_sha256": _hash(manifest),
                "market_features_used": False,
                "can_execute": False,
            }
        )
        binary_rows.append(
            BinaryTrainingRow(
                event_id=event_id,
                event_start_time=start.isoformat(),
                feature_as_of=(start - timedelta(seconds=1)).isoformat(),
                positive_outcome=positive,
                features=features,
                source_manifest_sha256=_hash(manifest),
            )
        )

    fitted = train_binary_candidate(
        binary_rows,
        model_family=nhl.MODEL_FAMILY,
        feature_names=FEATURE_NAMES,
        min_rows=300,
    )
    art = dict(fitted.artifact_payload)
    train_end = int(art["train_end_index"])
    cal_end = int(art["calibration_end_index"])
    names = list(FEATURE_NAMES)
    ordered = sorted(binary_rows, key=lambda row: row.event_start_time)
    X = np.array([[float(row.features[name]) for name in names] for row in ordered], dtype=float)
    mean = np.array(art["scaler_mean"], dtype=float)
    scale = np.array(art["scaler_scale"], dtype=float)
    coef = np.array(art["coefficients"], dtype=float)
    intercept = float(art["intercept"])
    X_cal = (X[train_end:cal_end] - mean) / scale
    logits = intercept + X_cal @ coef
    p_cal = (1.0 / (1.0 + np.exp(-logits))).tolist()
    y_cal = [1 if row.positive_outcome else 0 for row in ordered[train_end:cal_end]]
    fit_end = ordered[cal_end - 1].event_start_time
    bound = build_nhl_certification_bound_calibrator(
        [float(v) for v in p_cal],
        [int(v) for v in y_cal],
        fit_end_timestamp=fit_end,
    )
    assert bound.get("certification_calibrator_ready") is True
    candidate = replace(fitted, calibrator_payload=bound["calibrator_payload"])
    metrics = asdict(candidate.metrics)
    metrics.update(
        {
            "research_screen_pass": candidate.research_screen_pass,
            "historical_reconstruction": True,
            "market_features_used": False,
            "probability_publishable": False,
            "can_execute": False,
        }
    )
    record = {
        "candidate_id": "nhl-wilson-1",
        "created_at": "2026-02-01T00:00:00+00:00",
        "sport": "NHL",
        "league": "NHL",
        "model_family": nhl.MODEL_FAMILY,
        "model_artifact_version": nhl.expected_model_artifact_version(
            candidate.dataset_hash, "a" * 40
        ),
        "feature_schema_version": nhl.FEATURE_SCHEMA,
        "source_policy_id": nhl.SOURCE_POLICY,
        "training_dataset_hash": candidate.dataset_hash,
        "training_code_sha": "a" * 40,
        "artifact_checksum": _hash(dict(candidate.artifact_payload)),
        "artifact_payload": dict(candidate.artifact_payload),
        "calibrator_payload": dict(candidate.calibrator_payload),
        "validation_metrics": metrics,
        "training_rows": candidate.metrics.train_n,
        "calibration_rows": candidate.metrics.calibration_n,
        "test_rows": candidate.metrics.test_n,
        "research_screen_pass": True,
        "source_review_status": "REQUIRED",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }
    return training_rows, record


def test_wilson_bound_candidate_replays_clean_without_replay_calibrator_mismatch(monkeypatch):
    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)
    assert record["training_rows"] == train_n
    assert str(record["calibrator_payload"]["method"]) == "EMPIRICAL_WILSON_BINS_V1"
    db = _Database(candidates=[record], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert "REPLAY_CALIBRATOR_MISMATCH" not in result["blockers"]
    assert "SOURCE_REVIEW_REQUIRED" in result["blockers"]
    assert result["status"] == "CERTIFICATION_EVIDENCE_FAILED"
    assert result["replay_status"] == "PASS"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_tampered_wilson_bound_calibrator_still_mismatches(monkeypatch):
    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)
    tampered = deepcopy(record)
    payload = deepcopy(tampered["calibrator_payload"])
    bins = list(payload.get("bins") or [])
    assert bins
    first = dict(bins[0])
    first["calibrated_probability"] = min(0.999, float(first["calibrated_probability"]) + 0.05)
    bins[0] = first
    payload["bins"] = bins
    tampered["calibrator_payload"] = payload
    db = _Database(candidates=[tampered], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert "REPLAY_CALIBRATOR_MISMATCH" in result["blockers"]
    assert result["replay_status"] == "FAIL"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_identity_calibrator_remains_forbidden_even_with_frozen_corpus(monkeypatch):
    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)
    identity = deepcopy(record)
    identity["calibrator_payload"] = {
        "method": nhl.IDENTITY_CALIBRATION_METHOD,
        "training_n": cal_n,
        "selection_version": "FORWARD_CALIBRATION_SELECTION_V2",
        "bins": [],
    }
    identity["source_review_status"] = "PASS"
    db = _Database(candidates=[identity], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert "NHL_IDENTITY_CALIBRATOR_FORBIDDEN" in result["blockers"]
    assert result["status"] != "CERTIFICATION_EVIDENCE_PASS"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_replay_except_preserves_valueerror_code_not_type_name(monkeypatch):
    """Incident #1952: DETERMINISTIC_REPLAY_FAILED must keep the typed code."""
    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)

    def _boom(*_args, **_kwargs):
        raise ValueError("NHL_REPLAY_CALIBRATION_SPLIT_INVALID")

    # Raise after research fit so the except handler is the path under test.
    monkeypatch.setattr(nhl, "_calibration_block_raw_probabilities", _boom)
    db = _Database(candidates=[record], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert "DETERMINISTIC_REPLAY_FAILED:NHL_REPLAY_CALIBRATION_SPLIT_INVALID" in result["blockers"]
    assert "DETERMINISTIC_REPLAY_FAILED:ValueError" not in result["blockers"]
    assert result["replay_status"] == "FAIL"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_fit_end_before_last_calibration_row_start_blocks_replay(monkeypatch):
    """Incident #1952: early fit_end_timestamp vs last cal-row start is a hard fail."""
    from datetime import datetime, timedelta, timezone

    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)
    early = deepcopy(record)
    payload = dict(early["calibrator_payload"])
    # Last calibration row starts at corpus base + (cal_end-1) hours; push fit_end earlier.
    last_cal_start = datetime.fromisoformat(
        training_rows[int(early["artifact_payload"]["calibration_end_index"]) - 1][
            "event_start_time"
        ]
    )
    if last_cal_start.tzinfo is None:
        last_cal_start = last_cal_start.replace(tzinfo=timezone.utc)
    payload["fit_end_timestamp"] = (last_cal_start - timedelta(hours=2)).isoformat()
    early["calibrator_payload"] = payload
    db = _Database(candidates=[early], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert (
        "DETERMINISTIC_REPLAY_FAILED:NHL_REPLAY_FIT_END_BEFORE_CALIBRATION_BLOCK_END"
        in result["blockers"]
    )
    assert result["replay_status"] == "FAIL"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_receipt_disagreement_is_research_calibrator_hash_versus_bound_wilson(monkeypatch):
    """Reproduce the 2e9f1d14 FAIL vs 72fd57e7 PASS cause without rewriting receipts.

    The first immutable receipt compared train_binary_candidate's research
    calibrator hash to the persisted certification-bound Wilson payload.
    Those hashes differ, so the pre-#2810 comparison path emits
    REPLAY_CALIBRATOR_MISMATCH. The current verifier refits the bound Wilson
    calibrator and compares hashes exactly. Source review stays REQUIRED.
    """
    from dataclasses import asdict

    from v17.binary_candidate_lifecycle import BinaryTrainingRow, train_binary_candidate

    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)
    binary_rows = [
        BinaryTrainingRow(
            event_id=str(row["official_event_id"]),
            event_start_time=str(row["event_start_time"]),
            feature_as_of=str(row["feature_as_of"]),
            positive_outcome=bool(row["outcome_json"]["positive_outcome"]),
            features=dict(row["features"]),
            source_manifest_sha256=str(row["source_manifest_sha256"]),
        )
        for row in training_rows
    ]
    fitted = train_binary_candidate(
        binary_rows,
        model_family=nhl.MODEL_FAMILY,
        feature_names=FEATURE_NAMES,
        min_rows=300,
    )
    bound = dict(record["calibrator_payload"])
    research = dict(fitted.calibrator_payload)

    assert nhl._is_certification_bound_wilson(bound) is True
    assert _hash(research) != _hash(bound)
    # Pre-repair comparison path: research calibrator vs persisted bound Wilson.
    assert _hash(fitted.calibrator_payload) != _hash(bound)

    replayed = nhl._replay_certification_bound_calibrator(
        fitted,
        binary_rows,
        FEATURE_NAMES,
        fit_end_timestamp=bound.get("fit_end_timestamp"),
    )
    assert _hash(replayed) == _hash(bound)

    db = _Database(candidates=[record], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert "REPLAY_CALIBRATOR_MISMATCH" not in result["blockers"]
    assert "SOURCE_REVIEW_REQUIRED" in result["blockers"]
    assert result["replay_status"] == "PASS"
    assert result["source_review_status"] == "FAIL"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert asdict(fitted.metrics)["calibration_n"] == cal_n


def test_research_wilson_without_certification_version_still_hash_compares(monkeypatch):
    """A Wilson payload missing the bound version must not skip the hash check."""
    train_n, cal_n, test_n = _patch_small_split(monkeypatch)
    _ready_source(monkeypatch)
    training_rows, record = _wilson_bound_corpus(train_n + cal_n + test_n)
    unbound = deepcopy(record)
    payload = dict(unbound["calibrator_payload"])
    payload.pop("certification_calibrator_version", None)
    unbound["calibrator_payload"] = payload
    assert nhl._is_certification_bound_wilson(payload) is False
    db = _Database(candidates=[unbound], training_rows=training_rows)
    result = nhl.verify_nhl_candidate_certification_evidence(db, "nhl-wilson-1")
    assert "REPLAY_CALIBRATOR_MISMATCH" in result["blockers"]
    assert result["replay_status"] == "FAIL"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
