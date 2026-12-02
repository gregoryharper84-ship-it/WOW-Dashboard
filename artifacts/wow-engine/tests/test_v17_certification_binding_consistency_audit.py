"""Pure-function and read-only adapter tests for certification binding & publication consistency audit."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from v17.certification_binding_consistency_audit import (
    AMBIGUOUS_CHAMPION,
    BINDING_CURRENT,
    BLOCKED,
    CALIBRATOR_BINDING_MISMATCH,
    CERTIFICATION_BOUND_ARTIFACT_MISSING,
    CONSISTENT,
    INFORMATIONAL_DRIFT,
    NEWER_UNCERTIFIED_CANDIDATE,
    NO_CERTIFICATION_ROW,
    ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE,
    RUNTIME_ARTIFACT_NOT_CERTIFIED,
    CalibratorRecord,
    CertificationBindingRecord,
    FittedArtifactRecord,
    PredictionPublishabilityRecord,
    SportBindingSnapshot,
    audit_sport_binding_consistency,
    build_cross_sport_binding_consistency_report,
    run_certification_binding_consistency_audit,
)


def test_nba_real_symptom_newer_uncertified_candidate_is_informational():
    """Replicates incident #1950: daily NBA refit produces newer inactive challenger while cert holds 2026-11-24 pair."""
    snapshot = SportBindingSnapshot(
        sport="NBA",
        artifacts=(
            FittedArtifactRecord(
                artifact_id="597089bd-17fb-47f4-98eb-57201559e5cb",
                sport="NBA",
                model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_20261202T133250Z",
                active=False,
                promoted=False,
                created_at="2026-12-02T13:32:52+00:00",
            ),
            FittedArtifactRecord(
                artifact_id="edbadf70-15af-41a1-a4f1-e9ed64fc0527",
                sport="NBA",
                model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
                active=False,
                promoted=False,
                created_at="2026-11-24T13:34:06+00:00",
            ),
        ),
        calibrators=(
            CalibratorRecord(
                calibrator_id="6530f513-75f5-4bdd-afda-6a44778596eb",
                sport="NBA",
                calibrator_version="NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
                model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
                active=False,
                promoted=False,
                created_at="2026-11-24T13:34:07+00:00",
            ),
        ),
        certification=CertificationBindingRecord(
            sport="NBA",
            model_artifact_version="NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
            calibrator_version="NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
            capability_status="SHADOW",
            reason_code="CERTIFICATION_REPLAY_REQUIRED",
        ),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert result.consistency_status == INFORMATIONAL_DRIFT
    assert result.binding_state == NEWER_UNCERTIFIED_CANDIDATE
    assert result.blockers == ()
    assert result.informational_notices == (NEWER_UNCERTIFIED_CANDIDATE,)
    assert result.latest_fitted_artifact_version == "NBA_TEAM_EVENT_LOGISTIC_V1_20261202T133250Z"
    assert result.certification_bound_artifact_id == "edbadf70-15af-41a1-a4f1-e9ed64fc0527"
    assert result.bound_calibrator_id == "6530f513-75f5-4bdd-afda-6a44778596eb"
    assert result.can_execute is False
    assert result.automatic_promotion is False
    assert result.read_only is True


def test_nfl_real_symptom_row_publishable_artifact_not_publishable():
    """Replicates issue #1896: 451 NFL ML rows marked publishable joined to artifact with probability_publishable=false."""
    champion_id = "7fee1209-0bed-4bd0-aa0f-fc7a881eff80"
    predictions = tuple(
        PredictionPublishabilityRecord(
            prediction_id=f"nfl-pred-{idx:04d}",
            sport="NFL",
            model_artifact_id=champion_id,
            row_probability_publishable=True,
            calibration_health_status="PASS",
        )
        for idx in range(451)
    )
    snapshot = SportBindingSnapshot(
        sport="NFL",
        artifacts=(
            FittedArtifactRecord(
                artifact_id=champion_id,
                sport="NFL",
                model_artifact_version="NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb",
                lifecycle_state="CHAMPION",
                active=True,
                promoted=True,
                probability_publishable=False,
                calibrator_id="756379bd-f557-4508-8ecb-91a5d336ec64",
                certification_id="NFL_V17_TEMPORAL_CERT_5d603a873fbb5f98",
                created_at="2026-09-14T02:31:13+00:00",
            ),
        ),
        certification=CertificationBindingRecord(
            sport="NFL",
            certification_id="NFL_V17_TEMPORAL_CERT_5d603a873fbb5f98",
            artifact_id=champion_id,
            model_artifact_version="NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb",
            calibrator_id="756379bd-f557-4508-8ecb-91a5d336ec64",
            certification_status="CERTIFIED",
            probability_publishable=False,
        ),
        predictions=predictions,
    )

    result = audit_sport_binding_consistency(snapshot, max_sample_ids=5)
    assert result.consistency_status == BLOCKED
    assert ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE in result.blockers
    assert result.publication_contradictions.blocker_code == ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE
    assert result.publication_contradictions.contradiction_row_count == 451
    assert result.publication_contradictions.affected_artifact_ids == (champion_id,)
    assert len(result.publication_contradictions.sample_prediction_ids) == 5
    assert result.publication_contradictions.sample_prediction_ids[0] == "nfl-pred-0000"
    assert result.can_execute is False
    assert result.automatic_promotion is False


def test_binding_current_consistent():
    art_id = "art-clean-1"
    cal_id = "cal-clean-1"
    snapshot = SportBindingSnapshot(
        sport="MLB",
        artifacts=(
            FittedArtifactRecord(
                artifact_id=art_id,
                sport="MLB",
                model_artifact_version="MLB_V17_CLEAN_1",
                lifecycle_state="CHAMPION",
                active=True,
                promoted=True,
                probability_publishable=True,
                calibrator_id=cal_id,
                certification_id="CERT-MLB-1",
                created_at="2026-12-01T12:00:00+00:00",
            ),
        ),
        calibrators=(
            CalibratorRecord(
                calibrator_id=cal_id,
                sport="MLB",
                calibrator_version="MLB_PLATT_1",
                model_artifact_version="MLB_V17_CLEAN_1",
                artifact_id=art_id,
                active=True,
                promoted=True,
            ),
        ),
        certification=CertificationBindingRecord(
            sport="MLB",
            certification_id="CERT-MLB-1",
            artifact_id=art_id,
            model_artifact_version="MLB_V17_CLEAN_1",
            calibrator_id=cal_id,
            certification_status="CERTIFIED",
            probability_publishable=True,
        ),
        predictions=(
            PredictionPublishabilityRecord(
                prediction_id="mlb-pred-1",
                sport="MLB",
                model_artifact_id=art_id,
                row_probability_publishable=True,
            ),
        ),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert result.consistency_status == CONSISTENT
    assert result.binding_state == BINDING_CURRENT
    assert result.blockers == ()
    assert result.informational_notices == ()
    assert result.publication_contradictions.contradiction_row_count == 0


def test_adversarial_calibrator_swapped():
    snapshot = SportBindingSnapshot(
        sport="NBA",
        artifacts=(
            FittedArtifactRecord(
                artifact_id="art-nba-1",
                sport="NBA",
                model_artifact_version="NBA_V1_20261124",
                active=True,
                promoted=True,
                created_at="2026-11-24T13:34:06+00:00",
            ),
        ),
        calibrators=(
            CalibratorRecord(
                calibrator_id="cal-swapped",
                sport="NBA",
                calibrator_version="NBA_PLATT_20261124",
                model_artifact_version="NBA_V1_20261202_DIFFERENT",
                active=True,
            ),
        ),
        certification=CertificationBindingRecord(
            sport="NBA",
            model_artifact_version="NBA_V1_20261124",
            calibrator_version="NBA_PLATT_20261124",
        ),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert result.consistency_status == BLOCKED
    assert result.binding_state == CALIBRATOR_BINDING_MISMATCH
    assert CALIBRATOR_BINDING_MISMATCH in result.blockers


def test_adversarial_certification_points_to_deleted_artifact():
    snapshot = SportBindingSnapshot(
        sport="NFL",
        artifacts=(
            FittedArtifactRecord(
                artifact_id="art-existing",
                sport="NFL",
                model_artifact_version="NFL_V1_EXISTING",
                active=True,
                promoted=True,
                created_at="2026-12-01T00:00:00+00:00",
            ),
        ),
        certification=CertificationBindingRecord(
            sport="NFL",
            certification_id="CERT-DELETED",
            artifact_id="art-deleted-999",
            model_artifact_version="NFL_V1_DELETED",
        ),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert result.consistency_status == BLOCKED
    assert CERTIFICATION_BOUND_ARTIFACT_MISSING in result.blockers
    assert RUNTIME_ARTIFACT_NOT_CERTIFIED in result.blockers


def test_adversarial_multiple_active_champions_ambiguous():
    snapshot = SportBindingSnapshot(
        sport="NFL",
        artifacts=(
            FittedArtifactRecord(
                artifact_id="champ-1",
                sport="NFL",
                model_artifact_version="NFL_V1_A",
                lifecycle_state="CHAMPION",
                active=True,
                promoted=True,
                created_at="2026-12-02T00:00:00+00:00",
            ),
            FittedArtifactRecord(
                artifact_id="champ-2",
                sport="NFL",
                model_artifact_version="NFL_V1_B",
                lifecycle_state="CHAMPION",
                active=True,
                promoted=True,
                created_at="2026-12-01T00:00:00+00:00",
            ),
        ),
        certification=CertificationBindingRecord(
            sport="NFL",
            certification_id="CERT-1",
            artifact_id="champ-1",
            model_artifact_version="NFL_V1_A",
        ),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert result.consistency_status == BLOCKED
    assert result.binding_state == AMBIGUOUS_CHAMPION
    assert AMBIGUOUS_CHAMPION in result.blockers
    assert result.active_champion_artifact_ids == ("champ-1", "champ-2")
    assert result.runtime_registered_artifact_id is None


def test_adversarial_no_certification_row_and_unjoined_publishable_rows():
    snapshot = SportBindingSnapshot(
        sport="MLB",
        artifacts=(
            FittedArtifactRecord(
                artifact_id="c547a3c5-eee6-4115-ac0a-b772b09423fd",
                sport="MLB",
                model_artifact_version="MLB_V16_V2D_CONTEXT_SHARED_SIM_R1",
                lifecycle_state="PROSPECTIVE_CERTIFIED",
                active=True,
                promoted=True,
                probability_publishable=False,
                created_at="2026-09-01T02:16:35+00:00",
            ),
        ),
        certification=None,
        predictions=(
            PredictionPublishabilityRecord(
                prediction_id="mlb-unjoined-1",
                sport="MLB",
                model_artifact_id="d233092f-3d73-4986-8d76-33f51a9a4fee",
                row_probability_publishable=True,
            ),
        ),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert result.consistency_status == BLOCKED
    assert NO_CERTIFICATION_ROW in result.blockers
    assert ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE in result.blockers
    assert result.publication_contradictions.contradiction_row_count == 1
    assert result.publication_contradictions.affected_artifact_ids == (
        "d233092f-3d73-4986-8d76-33f51a9a4fee",
    )


def test_cross_sport_report_strictest_wins_and_safety_flags():
    nba = SportBindingSnapshot(
        sport="NBA",
        artifacts=(
            FittedArtifactRecord(
                artifact_id="nba-new",
                sport="NBA",
                model_artifact_version="NBA_NEW",
                created_at="2026-12-02T00:00:00+00:00",
            ),
            FittedArtifactRecord(
                artifact_id="nba-old",
                sport="NBA",
                model_artifact_version="NBA_OLD",
                created_at="2026-11-24T00:00:00+00:00",
            ),
        ),
        certification=CertificationBindingRecord(
            sport="NBA",
            model_artifact_version="NBA_OLD",
        ),
    )
    nhl = SportBindingSnapshot(sport="NHL")

    report = build_cross_sport_binding_consistency_report(
        [nba, nhl],
        audited_at="2026-12-02T17:00:00+00:00",
    )
    assert report["overall_status"] == BLOCKED
    assert report["can_execute"] is False
    assert report["automatic_promotion"] is False
    assert report["read_only"] is True
    assert report["summary"]["sports_audited"] == 2
    assert report["summary"]["blocked_sports"] == ["NHL"]
    assert report["summary"]["informational_drift_sports"] == ["NBA"]


@dataclass
class _FakeResult:
    data: list[dict[str, Any]]


class _FakeQuery:
    def __init__(self, rows: list[dict[str, Any]]):
        self._rows = list(rows)

    def select(self, _fields: str) -> "_FakeQuery":
        return self

    def eq(self, col: str, val: Any) -> "_FakeQuery":
        self._rows = [r for r in self._rows if r.get(col) == val]
        return self

    def order(self, col: str, *, desc: bool = False) -> "_FakeQuery":
        self._rows.sort(key=lambda r: str(r.get(col) or ""), reverse=desc)
        return self

    def limit(self, n: int) -> "_FakeQuery":
        self._rows = self._rows[:n]
        return self

    def in_(self, col: str, values: list[str]) -> "_FakeQuery":
        wanted = set(values)
        self._rows = [r for r in self._rows if str(r.get(col)) in wanted]
        return self

    def range(self, start: int, end: int) -> "_FakeQuery":
        self._rows = self._rows[start : end + 1]
        return self

    def execute(self) -> _FakeResult:
        # PostgREST caps every response at 1,000 rows.
        return _FakeResult(self._rows[:1000])


class _FakeDB:
    def __init__(self, tables: dict[str, list[dict[str, Any]]]):
        self._tables = tables

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self._tables.get(name, []))


def test_read_only_db_adapter_runs_across_sports():
    fake_db = _FakeDB(
        {
            "wow_basketball_team_event_model_artifacts": [
                {
                    "artifact_id": "nba-new",
                    "sport": "NBA",
                    "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261202T133250Z",
                    "promoted": False,
                    "active": False,
                    "created_at": "2026-12-02T13:32:52+00:00",
                },
                {
                    "artifact_id": "nba-old",
                    "sport": "NBA",
                    "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
                    "promoted": False,
                    "active": False,
                    "created_at": "2026-11-24T13:34:06+00:00",
                },
            ],
            "wow_basketball_team_event_calibrators": [
                {
                    "calibrator_id": "cal-old",
                    "sport": "NBA",
                    "calibrator_version": "NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
                    "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
                    "promoted": False,
                    "active": False,
                    "created_at": "2026-11-24T13:34:07+00:00",
                },
            ],
            "wow_basketball_team_event_certification": [
                {
                    "sport": "NBA",
                    "capability_status": "SHADOW",
                    "reason_code": "CERTIFICATION_REPLAY_REQUIRED",
                    "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
                    "calibrator_version": "NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
                    "updated_at": "2026-11-24T13:34:07+00:00",
                },
            ],
        }
    )

    report = run_certification_binding_consistency_audit(fake_db, sports=("NBA",))
    assert report["overall_status"] == INFORMATIONAL_DRIFT
    assert report["sports"]["NBA"]["binding_state"] == NEWER_UNCERTIFIED_CANDIDATE
    assert report["can_execute"] is False
    assert report["automatic_promotion"] is False
    assert report["read_only"] is True


def test_db_adapter_counts_every_contradiction_and_joins_older_artifacts():
    champion = {
        "artifact_id": "nfl-champion",
        "model_artifact_version": "NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb",
        "lifecycle_state": "CHAMPION",
        "active": True,
        "promoted": True,
        "probability_publishable": False,
        "calibrator_id": "cal-1",
        "created_at": "2026-09-01T00:00:00+00:00",
    }
    old_publishable = {
        "artifact_id": "nfl-old-publishable",
        "model_artifact_version": "NFL_OLD",
        "lifecycle_state": "RETIRED",
        "active": False,
        "promoted": False,
        "probability_publishable": True,
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    newer = [
        {
            "artifact_id": f"nfl-shadow-{i:03d}",
            "model_artifact_version": f"NFL_SHADOW_{i:03d}",
            "lifecycle_state": "SHADOW",
            "active": False,
            "promoted": False,
            "probability_publishable": False,
            "created_at": f"2026-11-{(i % 28) + 1:02d}T00:00:00+00:00",
        }
        for i in range(60)
    ]
    contradicting = [
        {
            "event_prediction_id": f"c-{i:05d}",
            "model_artifact_id": "nfl-champion",
            "model_probability_publishable": True,
            "calibration_health_status": "PASS",
            "created_at": "2026-11-30T00:00:00+00:00",
        }
        for i in range(1_741)
    ]
    consistent = [
        {
            "event_prediction_id": f"ok-{i:03d}",
            "model_artifact_id": "nfl-old-publishable",
            "model_probability_publishable": True,
            "calibration_health_status": "PASS",
            "created_at": "2026-02-01T00:00:00+00:00",
        }
        for i in range(5)
    ]
    fake_db = _FakeDB(
        {
            "wow_nfl_event_fitted_model_artifacts": newer + [champion, old_publishable],
            "wow_nfl_event_predictions": contradicting + consistent,
        }
    )

    report = run_certification_binding_consistency_audit(fake_db, sports=("NFL",))

    assert report["summary"]["total_publication_contradiction_rows"] == 1_741
    assert report["read_only"] is True
    assert report["can_execute"] is False


MLB_SPEC_ID = "d233092f-3d73-4986-8d76-33f51a9a4fee"
MLB_ARTIFACT_ID = "c547a3c5-eee6-4115-ac0a-b772b09423fd"


def _mlb_fake_db(ratifications: list[dict[str, Any]]) -> _FakeDB:
    return _FakeDB(
        {
            "wow_mlb_event_fitted_model_artifacts": [
                {
                    "artifact_id": MLB_ARTIFACT_ID,
                    "sport": "MLB",
                    "model_artifact_version": "MLB_V16_V2D_CONTEXT_SHARED_SIM_R1",
                    "lifecycle_state": "PROSPECTIVE_CERTIFIED",
                    "active": True,
                    "promoted": True,
                    "probability_publishable": False,
                    "created_at": "2026-09-01T02:16:35+00:00",
                    "baseline_spec_id": MLB_SPEC_ID,
                },
            ],
            "wow_mlb_publication_ratification": ratifications,
            "wow_event_predictions": [
                {
                    "event_prediction_id": f"mlb-{i:03d}",
                    "sport": "MLB",
                    "model_artifact_id": MLB_SPEC_ID,
                    "probability_publishable": True,
                    "calibration_health_status": "PASS",
                }
                for i in range(161)
            ],
        }
    )


def _ratification(ratification_id: str, decision: str, created_at: str) -> dict[str, Any]:
    return {
        "ratification_id": ratification_id,
        "spec_id": MLB_SPEC_ID,
        "decision": decision,
        "probability_publishable": decision == "RATIFIED",
        "created_at": created_at,
    }


def test_mlb_rows_bound_to_ratified_spec_are_not_contradictions():
    snapshot = SportBindingSnapshot(
        sport="MLB",
        predictions=(
            PredictionPublishabilityRecord(
                prediction_id="mlb-ratified-1",
                sport="MLB",
                model_artifact_id=MLB_SPEC_ID,
                row_probability_publishable=True,
            ),
        ),
        ratified_publication_ids=frozenset({MLB_SPEC_ID}),
    )

    result = audit_sport_binding_consistency(snapshot)
    assert ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE not in result.blockers
    assert result.publication_contradictions.contradiction_row_count == 0


def test_db_adapter_binds_mlb_to_latest_publication_ratification():
    fake_db = _mlb_fake_db(
        [
            _ratification("rat-1", "RATIFIED", "2026-09-03T02:48:15+00:00"),
            _ratification("rat-3", "RATIFIED", "2026-09-03T16:08:39+00:00"),
            _ratification("rat-2", "RATIFIED", "2026-09-03T15:30:49+00:00"),
        ]
    )

    report = run_certification_binding_consistency_audit(fake_db, sports=("MLB",))
    mlb = report["sports"]["MLB"]
    assert mlb["consistency_status"] == CONSISTENT
    assert mlb["binding_state"] == BINDING_CURRENT
    assert mlb["certification_id"] == "rat-3"
    assert mlb["certification_bound_artifact_id"] == MLB_ARTIFACT_ID
    assert mlb["publication_contradictions"]["contradiction_row_count"] == 0
    assert report["can_execute"] is False


def test_db_adapter_flags_mlb_rows_after_ratification_is_revoked():
    fake_db = _mlb_fake_db(
        [
            _ratification("rat-1", "RATIFIED", "2026-09-03T02:48:15+00:00"),
            _ratification("rat-2", "REVOKED", "2026-11-01T00:00:00+00:00"),
        ]
    )

    report = run_certification_binding_consistency_audit(fake_db, sports=("MLB",))
    mlb = report["sports"]["MLB"]
    assert mlb["consistency_status"] == BLOCKED
    assert NO_CERTIFICATION_ROW in mlb["blockers"]
    assert ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE in mlb["blockers"]
    assert mlb["publication_contradictions"]["contradiction_row_count"] == 161
