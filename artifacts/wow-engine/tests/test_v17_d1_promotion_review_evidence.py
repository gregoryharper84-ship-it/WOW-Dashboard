"""D1 promotion reviews must read the evidence the trainers and verifiers persist.

Regression for #1252: every production review (1,485 of 1,485 on 2026-12-14)
carried BRIER_COMPARISON_MISSING, SOURCE_REVIEW_REQUIRED and
CERTIFICATION_REPLAY_REQUIRED, including 82 NFL candidates whose trainer had
persisted a same-size incumbent comparison and one NHL candidate with an exact
replay PASS receipt. No champion/challenger evaluation was ever persisted.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from v17 import core_intelligence_compounding_runtime as runtime

CANDIDATES = "wow_d1_candidate_artifacts"
RECEIPTS = "wow_d1_certification_evidence_receipts"
EVALUATIONS = "wow_intelligence_challenger_evaluations"
REVIEWS = "wow_intelligence_promotion_reviews"
HASH = "a" * 64
CHECKSUM = "c" * 64


class _Query:
    def __init__(self, db, name):
        self._db, self._name = db, name
        self._in = None
        self._desc = None
        self._limit = None
        self._write = None

    def select(self, *_a, **_k):
        return self

    def order(self, field, desc=False, **_k):
        self._desc = (field, desc)
        return self

    def limit(self, value):
        self._limit = value
        return self

    def range(self, start, end):
        self._limit = end - start + 1
        return self

    def in_(self, field, values):
        self._in = (field, set(values))
        return self

    def upsert(self, rows, on_conflict=None, ignore_duplicates=False):
        assert ignore_duplicates is True, "intelligence ledgers are append-only"
        self._write = (rows, on_conflict)
        return self

    def execute(self):
        if self._write is not None:
            rows, key = self._write
            table = self._db.written.setdefault(self._name, {})
            for row in rows:
                table.setdefault(row[key], row)
            return SimpleNamespace(data=rows)
        if self._name in self._db.failing:
            raise RuntimeError("secret connection detail")
        rows = list(self._db.tables.get(self._name, []))
        if self._in:
            rows = [r for r in rows if r.get(self._in[0]) in self._in[1]]
        if self._desc:
            rows.sort(key=lambda r: str(r.get(self._desc[0]) or ""), reverse=self._desc[1])
        return SimpleNamespace(data=rows[: self._limit] if self._limit else rows)


class _Db:
    def __init__(self, failing=(), **tables):
        self.tables, self.written, self.failing = tables, {}, set(failing)

    def table(self, name):
        return _Query(self, name)


def _comparison(**overrides):
    # Values from production candidate NFL_EVENT_CONTEXT_LOGIT_V2_105ba1c5f79273e0_194aad2d3274.
    return {
        "passes": False,
        "champion_model_artifact_version": "NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb",
        "champion_model_family": "NFL_OUTRIGHT_WIN_LOGREG_V1",
        "champion_validation_n": 284,
        "candidate_validation_n": 284,
        "same_validation_n": True,
        "champion_brier": 0.23115896846749356,
        "candidate_brier": 0.227888220677856,
        "champion_log_loss": 0.6529250857823151,
        "candidate_log_loss": 0.645568011937399,
        "champion_ece": 0.04190465343842191,
        "candidate_ece": 0.0564850341902196,
        **overrides,
    }


def _candidate(candidate_id="nfl-1", *, comparison=None, created_at="2026-12-14T03:43:41Z", **overrides):
    metrics = {
        "calibrated_brier": 0.227888220677856,
        "calibrated_log_loss": 0.645568011937399,
        "ece": 0.0564850341902196,
        "baseline_brier": 0.25,
        "test_n": 284,
    }
    if comparison is not None:
        metrics["champion_comparison"] = comparison
    return {
        "candidate_id": candidate_id,
        "created_at": created_at,
        "sport": "NFL",
        "league": "NFL",
        "market_family": "OUTRIGHT_WINNER",
        "model_family": "NFL_EVENT_CONTEXT_LOGIT_V2",
        "model_artifact_version": f"NFL_EVENT_CONTEXT_LOGIT_V2_{candidate_id}",
        "training_dataset_hash": HASH,
        "artifact_checksum": CHECKSUM,
        "validation_metrics": metrics,
        "test_rows": 284,
        "source_review_status": "REQUIRED",
        **overrides,
    }


def _receipt(candidate, *, replay="PASS", source="FAIL", created_at="2026-12-14T04:00:00Z", **overrides):
    return {
        "candidate_id": candidate["candidate_id"],
        "model_artifact_version": candidate["model_artifact_version"],
        "training_dataset_hash": candidate["training_dataset_hash"],
        "artifact_checksum": candidate["artifact_checksum"],
        "replay_status": replay,
        "source_review_status": source,
        "created_at": created_at,
        **overrides,
    }


def _review(candidate, *receipts):
    (review,), _ = runtime._candidate_promotion_evidence(
        _Db(**{CANDIDATES: [candidate], RECEIPTS: list(receipts)})
    )
    return review


# --- champion comparison -------------------------------------------------

def test_persisted_incumbent_comparison_replaces_missing_comparison_with_the_real_verdict():
    review = _review(_candidate(comparison=_comparison()))

    assert review.champion_brier == pytest.approx(0.23115896846749356)
    assert review.brier_improvement == pytest.approx(0.0032707477896)
    assert "BRIER_COMPARISON_MISSING" not in review.blockers
    assert "BRIER_IMPROVEMENT_INSUFFICIENT" in review.blockers
    assert "CALIBRATION_WORSE" in review.blockers
    assert review.eligible_for_governed_review is False


def test_research_baseline_is_never_used_as_the_incumbent():
    review = _review(_candidate(comparison=None))

    assert review.champion_brier is None
    assert "BRIER_COMPARISON_MISSING" in review.blockers


@pytest.mark.parametrize(
    "overrides",
    [
        {"same_validation_n": False},
        {"same_validation_n": False, "champion_validation_n": 201},
        {"same_validation_n": True, "champion_validation_n": 201},
        {"candidate_validation_n": 201, "champion_validation_n": 201},
        {"champion_model_artifact_version": None},
        {"champion_brier": None},
        {"champion_brier": True},
        {"champion_brier": float("nan")},
        {"champion_brier": float("inf")},
        {"candidate_brier": 0.10},
    ],
)
def test_unpaired_or_unidentified_comparison_stays_missing(overrides):
    db = _Db(**{CANDIDATES: [_candidate(comparison=_comparison(**overrides))]})

    (review,), evaluations = runtime._candidate_promotion_evidence(db)

    assert "BRIER_COMPARISON_MISSING" in review.blockers
    assert evaluations == []


@pytest.mark.parametrize("comparison", ["passes", ["x"], 1])
def test_malformed_comparison_fails_closed(comparison):
    assert "BRIER_COMPARISON_MISSING" in _review(_candidate(comparison=comparison)).blockers


# --- certification replay receipts ---------------------------------------

def test_exact_replay_receipt_clears_only_the_replay_blocker():
    candidate = _candidate()
    review = _review(candidate, _receipt(candidate, replay="PASS", source="FAIL"))

    assert "CERTIFICATION_REPLAY_REQUIRED" not in review.blockers
    assert "SOURCE_REVIEW_REQUIRED" in review.blockers
    assert review.eligible_for_governed_review is False


def test_receipt_source_pass_cannot_grant_source_review():
    candidate = _candidate()
    review = _review(candidate, _receipt(candidate, replay="PASS", source="PASS"))

    assert "SOURCE_REVIEW_REQUIRED" in review.blockers


def test_newest_receipt_decides_so_a_later_failure_revokes_an_earlier_pass():
    candidate = _candidate()
    review = _review(
        candidate,
        _receipt(candidate, replay="PASS", created_at="2026-09-26T18:55:24Z"),
        _receipt(candidate, replay="FAIL", created_at="2026-10-10T04:14:34Z"),
    )

    assert "CERTIFICATION_REPLAY_REQUIRED" in review.blockers


@pytest.mark.parametrize(
    "mismatch",
    [
        {"candidate_id": "other"},
        {"model_artifact_version": "other"},
        {"training_dataset_hash": "b" * 64},
        {"artifact_checksum": "d" * 64},
    ],
)
def test_receipt_for_any_other_identity_is_ignored(mismatch):
    candidate = _candidate()
    review = _review(candidate, _receipt(candidate, **mismatch))

    assert "CERTIFICATION_REPLAY_REQUIRED" in review.blockers


def test_receipt_read_failure_is_typed_and_does_not_leak():
    db = _Db(failing=[RECEIPTS], **{CANDIDATES: [_candidate()]})

    with pytest.raises(runtime.CompoundingIntelligenceBoundaryError) as error:
        runtime._candidate_promotion_evidence(db)

    assert error.value.boundary.startswith(RECEIPTS)
    assert "secret connection detail" not in str(error.value)


# --- persisted champion/challenger evaluations ---------------------------

def test_cycle_persists_one_evaluation_per_distinct_comparison_and_is_idempotent():
    # Same fitted content re-registered under two training commits.
    db = _Db(**{CANDIDATES: [
        _candidate("sha-new", comparison=_comparison(), created_at="2026-12-14T03:43:41Z"),
        _candidate("sha-old", comparison=_comparison(), created_at="2026-12-11T03:43:41Z",
                   training_dataset_hash="b" * 64),
    ]})

    first = runtime.run_compounding_memory_cycle(db, base_summary={"hypotheses": []})
    second = runtime.run_compounding_memory_cycle(db, base_summary={"hypotheses": []})

    rows = list(db.written[EVALUATIONS].values())
    assert len(rows) == 1
    (row,) = rows
    assert row["challenger_id"] == "sha-old"
    assert row["holdout_n"] == 284
    assert row["champion_brier"] == pytest.approx(0.23115896846749356)
    assert row["eligible_for_review"] is False
    assert row["review_status"] == "SHADOW_VALIDATING"
    assert row["automatic_promotion_allowed"] is False
    assert row["can_execute"] is False
    assert "NFL_EVENT_LOGREG_PLATT_V1_5d603a873fbb" in row["cohort_key"]
    assert first["challenger_evaluation_n"] == second["challenger_evaluation_n"] == 1
    assert first["promotion_review_n"] == 2
    assert first["promotion_eligible_n"] == 0
    assert len(db.written[REVIEWS]) == 2


def test_every_clear_gate_still_only_reaches_governed_review():
    candidate = _candidate(
        comparison=_comparison(champion_brier=0.26, champion_ece=0.08),
        source_review_status="PASS",
    )
    review = _review(candidate, _receipt(candidate, replay="PASS", source="PASS"))

    assert review.blockers == ()
    assert review.status == "ELIGIBLE_FOR_GOVERNED_REVIEW"
    assert review.automatic_promotion is False
    assert review.probability_publishable is False
    assert review.can_execute is False
