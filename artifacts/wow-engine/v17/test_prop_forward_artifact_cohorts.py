from datetime import datetime, timedelta, timezone

import v17.fantasy_score_forward_cohort_runtime as fantasy_runtime
import v17.fantasy_score_forward_cohort_thesis_dedupe as fantasy_dedupe
import v17.prop_universal_forward_evidence as universal
import v17.prop_universal_forward_schema_repair  # install live/artifact guards


NOW = datetime(2026, 9, 16, 18, 0, tzinfo=timezone.utc)


class _Result:
    def __init__(self, data): self.data = data


class _Query:
    def __init__(self, db, table, rows):
        self.db = db
        self.table = table
        self.rows = list(rows)
        self._limit = None
    def select(self, *_args): return self
    def eq(self, field, value):
        self.rows = [row for row in self.rows if row.get(field) == value]
        return self
    def gt(self, field, value):
        self.rows = [row for row in self.rows if str(row.get(field) or "") > str(value)]
        return self
    def in_(self, field, values):
        allowed = set(values)
        self.rows = [row for row in self.rows if row.get(field) in allowed]
        return self
    def order(self, field, desc=False):
        self.rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        return self
    def limit(self, value): self._limit = value; return self
    def range(self, start, end): self.rows = self.rows[start:end + 1]; return self
    def execute(self):
        data = self.rows[: self._limit] if self._limit is not None else self.rows
        return _Result(data)


class _Db:
    def __init__(self, tables): self.tables = {name: list(rows) for name, rows in tables.items()}
    def table(self, name): return _Query(self, name, self.tables.setdefault(name, []))


def _snapshot():
    return {
        "source_snapshot_id": "00000000-0000-0000-0000-000000000001",
        "captured_at": (NOW - timedelta(minutes=10)).isoformat(),
        "event_id": "WNBA:TEST",
        "event_start_time": (NOW + timedelta(hours=2)).isoformat(),
        "sport": "WNBA",
        "player": "Player A",
        "stat_type": "POINTS",
        "line": 20.5,
        "hydration_status": "PASS",
        "blockers": [],
    }


def _generic_scored(version):
    return {
        "probability_publishable": False,
        "research_only": True,
        "research_model_output": {
            "raw_specialist_probability": 0.61,
            "provider_identity": universal.PROVIDER,
            "model_family": "WNBA_PROP_POISSON_LOGGLM_V1",
            "model_artifact_version": version,
            "model_artifact_checksum": ("a" if version == "A" else "b") * 64,
            "feature_schema_version": "PROP_FEATURES_V1",
            "calibration_version": "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1",
            "model_timestamp": NOW.isoformat(),
        },
    }


def test_generic_prediction_identity_changes_when_exact_artifact_changes():
    a, blockers_a = universal._prediction_payload(
        sport="WNBA", stat_type="POINTS", snapshot=_snapshot(), direction="MORE",
        scored=_generic_scored("A"), now=NOW,
    )
    b, blockers_b = universal._prediction_payload(
        sport="WNBA", stat_type="POINTS", snapshot=_snapshot(), direction="MORE",
        scored=_generic_scored("B"), now=NOW,
    )
    assert blockers_a == ()
    assert blockers_b == ()
    assert a is not None and b is not None
    assert a["prediction_id"] != b["prediction_id"]
    assert a["calibration_version"] == "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1"
    assert b["calibration_version"] == "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1"
    assert "calibrator_version" not in a


def _fantasy_prediction(index, artifact):
    checksum = ("c" if artifact == "A" else "d") * 64
    return {
        "prediction_id": f"{artifact}-{index}",
        "source_snapshot_id": f"s-{artifact}-{index}",
        "event_id": f"NBA:{artifact}:{index}",
        "event_start_time": (NOW - timedelta(hours=1)).isoformat(),
        "model_timestamp": (NOW - timedelta(hours=4)).isoformat(),
        "locked_at": (NOW - timedelta(hours=4)).isoformat(),
        "player": f"Player {index}",
        "stat_type": "FANTASY_SCORE",
        "line": 30.5,
        "direction": "MORE",
        "fantasy_score_lane": "NBA",
        "market_family": "NBA_FANTASY_SCORE",
        "evidence_source_kind": fantasy_runtime.EVIDENCE_SOURCE_KIND,
        "model_family": "NBA_FANTASY_SCORE",
        "model_artifact_version": f"NBA_FS_{artifact}",
        "model_artifact_checksum": checksum,
        "scoring_profile_id": "PRIZEPICKS_NBA_FANTASY_V1",
        "scoring_profile_sha256": "e" * 64,
        "calibration_version": "UNAVAILABLE_CANDIDATE_ONLY",
    }


def test_fantasy_phase_threshold_cannot_be_reached_by_mixing_two_artifacts():
    # 150 settled observations on A + 150 on B is not a 300-row cohort.
    predictions = [
        *[_fantasy_prediction(i, "A") for i in range(150)],
        *[_fantasy_prediction(i, "B") for i in range(150)],
    ]
    outcomes = [
        {
            "prediction_id": row["prediction_id"],
            "actual_stat": 35.0,
            "settlement_timestamp": NOW.isoformat(),
            "void": False,
        }
        for row in predictions
    ]
    db = _Db({"wow_predictions": predictions, "wow_outcomes": outcomes})
    readiness = fantasy_dedupe._lane_readiness(db, fantasy_runtime.LANE_SPECS["NBA"])
    assert readiness["forward_settled_source_n"] == 300  # audit total only
    assert readiness["aggregate_counts_are_certification_authority"] is False
    assert readiness["strongest_single_artifact_settled_n"] == 150
    assert readiness["status"] == "PHASE_A_FORWARD_COHORT_BUILDING"
    assert readiness["remaining_to_phase_b"] == 50
    assert sorted(row["forward_settled_n"] for row in readiness["artifact_cohorts"]) == [150, 150]
    assert readiness["certification_counting_basis"] == "EXACT_ARTIFACT_COHORT_ONLY"
    assert readiness["can_execute"] is False


def _generic_prediction(index, artifact):
    return {
        "prediction_id": f"g-{artifact}-{index}",
        "event_id": f"WNBA:{artifact}:{index}",
        "event_start_time": (NOW - timedelta(hours=1)).isoformat(),
        "model_timestamp": (NOW - timedelta(hours=4)).isoformat(),
        "locked_at": (NOW - timedelta(hours=4)).isoformat(),
        "player": f"Player {index}",
        "sport": "WNBA",
        "stat_type": "POINTS",
        "line": 20.5,
        "direction": "MORE",
        "model_provider_identity": universal.PROVIDER,
        "evidence_source_kind": universal.EVIDENCE_SOURCE_KIND,
        "feature_schema_version": "PROP_FEATURES_V1",
        "model_family": "WNBA_PROP_POISSON_LOGGLM_V1",
        "model_artifact_version": f"WNBA_POINTS_{artifact}",
        "model_artifact_checksum": ("f" if artifact == "A" else "1") * 64,
        "calibration_version": "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1",
    }


def test_generic_readiness_exposes_artifact_cohorts_instead_of_mixed_certification_count():
    predictions = [
        *[_generic_prediction(i, "A") for i in range(3)],
        *[_generic_prediction(i, "B") for i in range(4)],
    ]
    outcomes = [
        {
            "prediction_id": row["prediction_id"],
            "actual_stat": 22.0,
            "settlement_timestamp": NOW.isoformat(),
            "void": False,
        }
        for row in predictions
    ]
    db = _Db({"wow_predictions": predictions, "wow_outcomes": outcomes})
    readiness = universal._route_readiness(db, "WNBA", "POINTS")
    assert readiness["forward_settled_n"] == 7
    assert readiness["aggregate_counts_are_certification_authority"] is False
    assert sorted(row["forward_settled_n"] for row in readiness["artifact_cohorts"]) == [3, 4]
    assert readiness["certification_counting_basis"] == "EXACT_ARTIFACT_COHORT_ONLY"
    assert readiness["can_execute"] is False


def test_readiness_buckets_are_disjoint_typed_and_additive():
    def pred(pid, event, direction="MORE"):
        row = _generic_prediction(0, "A")
        row.update({"prediction_id": pid, "event_id": event, "direction": direction})
        return row

    predictions = [
        pred("p-settled", "E1"), pred("p-void", "E2"), pred("p-incomplete", "E3"),
        pred("p-none", "E4"), pred("p-twin-more", "E5"), pred("p-twin-less", "E5", "LESS"),
    ]
    outcomes = [
        {"prediction_id": "p-settled", "actual_stat": 22.0, "settlement_timestamp": NOW.isoformat(), "void": False},
        {"prediction_id": "p-void", "actual_stat": None, "settlement_timestamp": NOW.isoformat(), "void": True},
        {"prediction_id": "p-incomplete", "actual_stat": None, "settlement_timestamp": None, "void": False},
    ]
    db = _Db({"wow_predictions": predictions, "wow_outcomes": outcomes})
    readiness = universal._route_readiness(db, "WNBA", "POINTS")
    assert readiness["forward_prediction_n"] == 5
    assert readiness["forward_settled_n"] == 1
    assert readiness["forward_unsettled_n"] == 4
    assert readiness["settlement_error_n"] == 1
    assert readiness["unresolved_n"] == 3
    assert readiness["duplicate_independent_thesis_n"] == 1
    assert readiness["forward_prediction_n"] == (
        readiness["forward_settled_n"] + readiness["unresolved_n"] + readiness["settlement_error_n"]
    )
    assert readiness["can_execute"] is False


def test_thesis_accounting_settled_twin_and_void_incomplete_rows():
    # Review gaps on #3175: a thesis with one settled and one incomplete
    # prediction is settled, and a void row is unresolved even if incomplete.
    def pred(pid, event, direction="MORE"):
        row = _generic_prediction(0, "A")
        row.update({"prediction_id": pid, "event_id": event, "direction": direction})
        return row

    predictions = [pred("p-ok", "E1"), pred("p-bad", "E1", "LESS"), pred("p-void-inc", "E2")]
    outcomes = [
        {"prediction_id": "p-ok", "actual_stat": 22.0, "settlement_timestamp": NOW.isoformat(), "void": False},
        {"prediction_id": "p-bad", "actual_stat": None, "settlement_timestamp": None, "void": False},
        {"prediction_id": "p-void-inc", "actual_stat": None, "settlement_timestamp": None, "void": True},
    ]
    db = _Db({"wow_predictions": predictions, "wow_outcomes": outcomes})
    accounting = universal._thesis_accounting(db, predictions, {"p-ok"})
    assert accounting == {"unresolved_n": 1, "settlement_error_n": 0,
                          "duplicate_independent_thesis_n": 1}


def test_unsettled_classification_ignores_out_of_scope_outcome_rows():
    # Defensive path in _unsettled_outcome_classes: an outcome adapter that
    # returns an extra prediction_id must not classify an unrelated row.
    class _UnfilteredOutcomeDb(_Db):
        def table(self, name):
            query = super().table(name)
            if name == "wow_outcomes":
                query.in_ = lambda field, values: query
            return query

    prediction = _generic_prediction(0, "A")
    prediction["prediction_id"] = "p-in-scope"
    prediction["event_id"] = "WNBA:SCOPE"
    outcomes = [
        {"prediction_id": "p-in-scope", "actual_stat": None, "settlement_timestamp": None, "void": False},
        {"prediction_id": "p-extraneous", "actual_stat": None, "settlement_timestamp": None, "void": False},
    ]
    db = _UnfilteredOutcomeDb({"wow_predictions": [prediction], "wow_outcomes": outcomes})
    classes = universal._unsettled_outcome_classes(db, ["p-in-scope"])
    assert classes == {"p-in-scope": "SETTLEMENT_INCOMPLETE"}
    assert "p-extraneous" not in classes
    accounting = universal._thesis_accounting(db, [prediction], set())
    assert accounting == {"unresolved_n": 0, "settlement_error_n": 1,
                          "duplicate_independent_thesis_n": 0}


def test_thesis_accounting_excludes_prediction_without_thesis_key():
    # Defensive path in _thesis_accounting: a row with an incomplete thesis
    # identity must be excluded from every thesis bucket and duplicate count.
    valid = _generic_prediction(0, "A")
    invalid = _generic_prediction(1, "A")
    invalid["prediction_id"] = "p-invalid-key"
    invalid["event_id"] = ""
    predictions = [valid, invalid]
    outcomes = [
        {"prediction_id": valid["prediction_id"], "actual_stat": None,
         "settlement_timestamp": None, "void": False},
    ]
    db = _Db({"wow_predictions": predictions, "wow_outcomes": outcomes})
    accounting = universal._thesis_accounting(db, predictions, set())
    assert accounting == {"unresolved_n": 0, "settlement_error_n": 1,
                          "duplicate_independent_thesis_n": 0}
    readiness = universal._route_readiness(db, "WNBA", "POINTS")
    assert readiness["forward_prediction_n"] == 1
    assert readiness["forward_unsettled_n"] == 1
    assert readiness["unresolved_n"] == 0
    assert readiness["settlement_error_n"] == 1
    assert readiness["duplicate_independent_thesis_n"] == 0
