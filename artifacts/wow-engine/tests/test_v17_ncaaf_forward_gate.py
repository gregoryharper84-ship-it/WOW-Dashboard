"""NCAAF forward certification gate (owner decision Greg 2026-12-08 19:43 UTC,
"Let's do 200 games", #433): the NFL/NHL/NCAAB moneyline forward gate with a
200-game graded minimum. Past graded games count when scored with the frozen
NCAAF lower bound (#3094/#3096). Evidence only: it never publishes, promotes or
certifies. Fails closed."""
from __future__ import annotations

import math

import pytest

import v17.forward_bound_calibrator as fbc
import v17.forward_evidence as fe
from v17.forward_evidence import FORWARD_GATE_POLICIES, forward_certification_gate, scorecard

POLICY_ID = "NCAAF_FORWARD_GATE_V1_OWNER_2026_12_08"


def _row(i, p_home, outcome, lower=None):
    y = 1.0 if outcome == "HOME" else 0.0
    p_out = p_home if outcome == "HOME" else 1 - p_home
    row = {"official_event_id": f"ncaaf-{i}", "probabilities": {"HOME": p_home, "AWAY": 1 - p_home},
           "outcome": outcome, "outcome_probability": p_out, "brier": (p_home - y) ** 2,
           "log_loss": -math.log(p_out)}
    if lower is not None:
        row["calibrated_lower_bound"] = lower
    return row


def _good(n, lower=None, p_home=0.72):
    wins = round(n * p_home)
    return [_row(i, p_home, "HOME" if i < wins else "AWAY", lower) for i in range(n)]


def _policy_gate(rows):
    policy = FORWARD_GATE_POLICIES["NCAAF"]
    return forward_certification_gate(rows, sport="NCAAF", min_forward=policy["min_forward"],
                                      policy_id=policy["policy_id"])


def test_policy_is_the_owner_decision_200_games():
    assert FORWARD_GATE_POLICIES["NCAAF"] == {"policy_id": POLICY_ID, "min_forward": 200}
    # Other sports keep their own minimums.
    assert FORWARD_GATE_POLICIES["NCAAB"]["min_forward"] == 200
    assert FORWARD_GATE_POLICIES["NHL"]["min_forward"] == 50


def test_minimum_is_200_games():
    short = _policy_gate(_good(199, lower=0.6))
    assert short["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert short["blockers"] == ["FORWARD_GRADED_N_199_LT_200"]
    out = _policy_gate(_good(200, lower=0.6))
    assert out["status"] == "PASS" and out["blockers"] == []
    assert out["policy_id"] == POLICY_ID
    assert out["can_execute"] is False and out["probability_publishable"] is False


def test_thresholds_are_unchanged_from_the_other_sports():
    # A miscalibrated sample of the minimum size still fails.
    rows = [_row(i, 0.9, "HOME" if i < 100 else "AWAY", 0.85) for i in range(200)]
    out = _policy_gate(rows)
    assert out["status"] == "FAIL" and out["blockers"]


def test_research_candidate_without_lower_bound_fails_closed_at_any_size():
    out = _policy_gate(_good(500))
    assert out["status"] == "FAIL"
    assert out["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]


class _Q:
    def __init__(self, data):
        self.data = data

    def select(self, *_a):
        return self

    def eq(self, *_a):
        return self

    def limit(self, *_a):
        return self

    def execute(self):
        return self


class _DB:
    def __init__(self, graded):
        self.graded = graded

    def table(self, name):
        if name == fe.GRADED_VIEW:
            return _Q(self.graded)
        return _Q([{"official_event_id": row["official_event_id"]} for row in self.graded])


def test_ncaaf_scorecard_without_a_bound_carries_the_gate_and_fails_closed():
    card = scorecard(_DB(_good(77)), {"registration_id": "r", "sport": "NCAAF"})
    gate = card["certification_gate"]
    assert gate["minimum_forward_required"] == 200 and gate["graded_n"] == 77
    assert gate["blockers"] == ["FORWARD_GRADED_N_77_LT_200"]
    big = scorecard(_DB(_good(250)), {"registration_id": "r", "sport": "NCAAF"})["certification_gate"]
    assert big["status"] == "FAIL" and big["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]


def test_ncaaf_past_games_count_with_the_frozen_bound():
    frozen = fbc.load_frozen(fbc.NCAAF_BOUND_CALIBRATOR_ID)
    reg = {"registration_id": "r", "sport": "NCAAF"}
    card = scorecard(_DB(_good(77)), reg, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=frozen["bins"])
    gate = card["certification_gate"]
    assert gate["retrospective_n"] == 77 and gate["prospective_n"] == 0
    assert gate["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert gate["blockers"] == ["FORWARD_GRADED_N_77_LT_200"]
    full = scorecard(_DB(_good(200)), reg, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=frozen["bins"])["certification_gate"]
    assert full["retrospective_n"] == 200 and full["graded_n"] == 200
    assert full["policy_id"] == POLICY_ID
    # 0.72 maps to the frozen bin with raw_mean 0.7123 (Wilson lower 0.645); hit rate 0.72.
    assert full["status"] == "PASS" and full["blockers"] == []
    assert full["can_execute"] is False and full["probability_publishable"] is False


# --- Held-out replay group (owner decision Greg 2026-12-08 19:58 UTC) ---------------------

from v17.forward_evidence_adapters import NCAAFResultFormAdapter  # noqa: E402

REPLAY = fe.load_holdout_replay(fbc.NCAAF_HOLDOUT_REPLAY_ID)
BINS = fbc.load_frozen(fbc.NCAAF_BOUND_CALIBRATOR_ID)["bins"]
NCAAF_REGISTRATION = {"registration_id": "c8eab69f-6c3a-468d-98d0-f3688531f9f9", "sport": "NCAAF",
                      "artifact_checksum": "2f8fa088e4840904c37f3b2efae7a322df7605ce812aa06ea569246a2e8fec1b"}


def test_holdout_replay_is_the_registered_candidates_untouched_test_block():
    block = REPLAY["block"]
    assert REPLAY["binding"]["registration_id"] == NCAAF_REGISTRATION["registration_id"]
    assert REPLAY["binding"]["artifact_checksum"] == NCAAF_REGISTRATION["artifact_checksum"]
    assert block["name"] == "CANDIDATE_CHRONOLOGICAL_UNTOUCHED_TEST_BLOCK"
    assert (block["index_start"], block["index_end_exclusive"], block["n"]) == (3200, 4001, 801)
    assert block["raw_brier"] == block["registered_raw_brier"]  # exact reproduction of the registration
    assert block["corpus"]["dataset_hash_matches_registered"] is True
    assert block["model_fit_used_block"] is False and block["bound_fit_used_block"] is False
    assert block["captured_before_kickoff"] is False  # it stays labelled as replay
    # The frozen bound was fit on the block before this one.
    assert fbc.load_frozen(fbc.NCAAF_BOUND_CALIBRATOR_ID)["fit"]["index_end_exclusive"] == block["index_start"]
    # Forward NCAAF captures start 2026-11-27, after the block ends.
    assert block["last_event_start"] < "2026-11-26"
    assert REPLAY["rows_sha256"] == NCAAFResultFormAdapter.holdout_replay_sha256 == fe.holdout_rows_sha256(REPLAY["rows"])
    assert REPLAY["can_execute"] is False and REPLAY["probability_publishable"] is False


def test_holdout_replay_alone_passes_the_200_game_gate():
    cohort, overlap = fe._holdout_cohort(REPLAY["rows"], set(), BINS)
    assert overlap == 0 and len(cohort) == 801
    gate = _policy_gate(cohort)
    assert gate["status"] == "PASS" and gate["blockers"] == []
    assert gate["brier"] == pytest.approx(REPLAY["block"]["raw_brier"])  # identity calibrator
    assert gate["lower_bound_reliability_gap"] > 0.1


def test_scorecard_counts_the_holdout_as_a_labelled_group_and_keeps_the_live_check_separate():
    card = scorecard(_DB(_good(77)), NCAAF_REGISTRATION, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=BINS, holdout_rows=REPLAY["rows"], holdout_replay_id=fbc.NCAAF_HOLDOUT_REPLAY_ID)
    gate = card["certification_gate"]
    assert gate["cohort"] == "HOLDOUT_REPLAY_PLUS_RETROSPECTIVE_FROZEN_BOUND_PLUS_PROSPECTIVE"
    assert (gate["holdout_replay_n"], gate["retrospective_n"], gate["prospective_n"]) == (801, 77, 0)
    assert gate["graded_n"] == 878 and gate["status"] == "PASS" and gate["blockers"] == []
    assert gate["holdout_decision"] == fe.HOLDOUT_REPLAY_DECISION
    assert gate["holdout_replay_check"]["status"] == "PASS"
    assert gate["live_check"]["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert gate["can_execute"] is False and gate["probability_publishable"] is False
    # The card's own top-line metrics stay forward-only.
    assert card["graded_n"] == 77


def test_a_game_already_captured_forward_is_not_counted_twice():
    forward = _good(5)
    forward[0]["official_event_id"] = REPLAY["rows"][0]["official_event_id"]
    gate = scorecard(_DB(forward), NCAAF_REGISTRATION, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=BINS, holdout_rows=REPLAY["rows"])["certification_gate"]
    assert (gate["holdout_replay_n"], gate["holdout_replay_overlap_excluded"]) == (800, 1)


def test_holdout_needs_the_frozen_bound():
    no_bound = scorecard(_DB(_good(77)), NCAAF_REGISTRATION, holdout_rows=REPLAY["rows"])["certification_gate"]
    assert no_bound["graded_n"] == 77 and "holdout_replay_n" not in no_bound
    no_bins = scorecard(_DB(_good(77)), NCAAF_REGISTRATION, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                        holdout_rows=REPLAY["rows"])["certification_gate"]
    assert "holdout_replay_n" not in no_bins and no_bins["status"] == "FAIL"


def test_a_failing_live_check_still_fails_the_gate_with_the_holdout():
    bad = [dict(row, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID, selected_outcome="HOME",
                calibrated_lower_bound=0.85)
           for row in [_row(i, 0.9, "HOME" if i < 100 else "AWAY") for i in range(200)]]
    gate = scorecard(_DB(bad), NCAAF_REGISTRATION, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=BINS, holdout_rows=REPLAY["rows"])["certification_gate"]
    assert gate["live_check"]["status"] == "FAIL"
    assert gate["status"] == "FAIL" and "FORWARD_PROSPECTIVE_LIVE_CHECK_FAILED" in gate["blockers"]


class _Pinned:
    holdout_replay_id = fbc.NCAAF_HOLDOUT_REPLAY_ID
    holdout_replay_sha256 = REPLAY["rows_sha256"]


def test_resolve_is_active_only_for_the_pinned_replay_of_this_registration():
    active = fe.resolve_holdout_replay(_Pinned(), NCAAF_REGISTRATION)
    assert active["status"] == "ACTIVE" and active["n"] == 801 and len(active["_rows"]) == 801
    assert fe.resolve_holdout_replay(object(), NCAAF_REGISTRATION) == {"status": "NOT_CONFIGURED"}
    wrong_pin = type("W", (_Pinned,), {"holdout_replay_sha256": "0" * 64})()
    assert fe.resolve_holdout_replay(wrong_pin, NCAAF_REGISTRATION)["status"] == "FORWARD_HOLDOUT_REPLAY_DIGEST_MISMATCH"
    other = dict(NCAAF_REGISTRATION, registration_id="86fc62fd-7469-4971-9497-f9391b2efdd9")
    assert fe.resolve_holdout_replay(_Pinned(), other)["status"] == "FORWARD_HOLDOUT_REPLAY_REGISTRATION_MISMATCH"
    missing = type("M", (_Pinned,), {"holdout_replay_id": "NO_SUCH_REPLAY"})()
    assert fe.resolve_holdout_replay(missing, NCAAF_REGISTRATION)["status"] == "FORWARD_HOLDOUT_REPLAY_UNAVAILABLE"


@pytest.mark.parametrize("mutate, code", [
    (lambda d: d["rows"][0]["probabilities"].update(HOME=0.99), "FORWARD_HOLDOUT_REPLAY_ROW_INVALID"),
    (lambda d: d["rows"][0].update(outcome="AWAY" if d["rows"][0]["outcome"] == "HOME" else "HOME"),
     "FORWARD_HOLDOUT_REPLAY_DIGEST_MISMATCH"),
    (lambda d: d.update(can_execute=True), "FORWARD_HOLDOUT_REPLAY_SCHEMA_INVALID"),
    (lambda d: d["rows"].append(dict(d["rows"][0])), "FORWARD_HOLDOUT_REPLAY_ROW_INVALID"),
])
def test_tampered_replay_is_rejected(tmp_path, monkeypatch, mutate, code):
    import copy
    import json

    document = copy.deepcopy(REPLAY)
    mutate(document)
    (tmp_path / "ncaaf_holdout_replay_v1.json").write_text(json.dumps(document))
    monkeypatch.setattr(fe, "HOLDOUT_REPLAY_DIR", tmp_path)
    with pytest.raises(fe.ForwardEvidenceBlocked) as exc:
        fe.load_holdout_replay(fbc.NCAAF_HOLDOUT_REPLAY_ID)
    assert exc.value.code == code
