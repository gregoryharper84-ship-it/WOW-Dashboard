from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from v17.experiments.elite_source_cohort import pick_ledger as ledger


def h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def slip(when="2026-12-21T17:00:00Z"):
    return {"slip_id": "slip-1", "source": "ELITE", "source_receipt_sha256": h("receipt"),
            "captured_at": when, "event_start": "2026-12-21T19:00:00Z", "platform": "Kalshi",
            "rights_approved": True, "rights_attestation_ref": "owner-rights-receipt-1"}


def legs():
    return [
        {"leg_id": "leg-1", "event_id": "evt-1", "player_id": "p-1", "player_name": "Player One",
         "team": "AAA", "sport": "NBA", "market": "player_prop", "stat": "points",
         "threshold": "25.5", "side": "MORE"},
        {"leg_id": "leg-2", "event_id": "evt-1", "player_id": "p-2", "player_name": "Player Two",
         "team": "BBB", "sport": "NBA", "market": "player_prop", "stat": "rebounds",
         "threshold": "9.5", "side": "LESS"},
    ]


def official(actual="30", receipt="final-1", **overrides):
    row = {"official_receipt_sha256": h(receipt), "grading_source": "OFFICIAL_STATS",
           "event_id": "evt-1", "player_id": "p-1", "stat": "points", "actual_value": actual,
           "settlement_status": "FINAL", "graded_at": "2026-12-22T04:00:00Z"}
    row.update(overrides)
    return row


def test_append_and_exact_replay_are_idempotent(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    first = ledger.record_slip(db, slip(), legs())
    replay = ledger.record_slip(db, slip(), legs())
    assert first["status"] == "APPENDED" and first["timing_class"] == "PREGAME"
    assert replay["status"] == "IDEMPOTENT_REPLAY"
    assert db.execute("select count(*) from slips").fetchone()[0] == 1
    assert db.execute("select count(*) from legs").fetchone()[0] == 2


def test_live_capture_is_not_misclassified_as_pregame(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    result = ledger.record_slip(db, slip("2026-12-21T19:00:00Z"), legs())
    assert result["timing_class"] == "LIVE"


def test_raw_private_discord_fields_are_rejected(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    try:
        ledger.record_slip(db, slip() | {"raw_text": "private"}, legs())
    except ledger.LedgerError as exc:
        assert str(exc) == "RAW_PRIVATE_SOURCE_CONTENT_FORBIDDEN"
    else:
        raise AssertionError("private content accepted")


def test_elite_capture_requires_rights_attestation(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    try:
        ledger.record_slip(db, slip() | {"rights_approved": False, "rights_attestation_ref": None}, legs())
    except ledger.LedgerError as exc:
        assert str(exc) == "SOURCE_CAPTURE_RIGHTS_NOT_ATTESTED"
    else:
        raise AssertionError("unapproved source capture accepted")


def test_conflicting_and_partial_replays_cannot_rewrite_pick_records(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    changed = legs()
    changed[0] = changed[0] | {"threshold": "26.5"}
    for changed_legs, expected in ((changed, "IMMUTABLE_LEG_CONFLICT"), (legs()[:1], "IMMUTABLE_LEG_SET_CONFLICT")):
        try:
            ledger.record_slip(db, slip(), changed_legs)
        except ledger.LedgerError as exc:
            assert str(exc) == expected
        else:
            raise AssertionError("conflicting replay accepted")


def test_sqlite_triggers_reject_pick_updates_and_deletes(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    for statement in ("update slips set platform='other'", "delete from slips",
                      "update legs set threshold='1'", "delete from legs"):
        try:
            db.execute(statement)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError(f"mutation allowed: {statement}")


def test_grader_requires_exact_event_player_and_stat_identity(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    try:
        ledger.grade_leg(db, "leg-1", official(player_id="wrong"))
    except ledger.LedgerError as exc:
        assert str(exc) == "OFFICIAL_GRADE_IDENTITY_MISMATCH"
    else:
        raise AssertionError("mismatched official row graded")


def test_more_less_push_and_official_grade_replay(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    win = ledger.grade_leg(db, "leg-1", official(actual="26"))
    replay = ledger.grade_leg(db, "leg-1", official(actual="26"))
    push = ledger.grade_leg(db, "leg-2", official(
        actual="9.5", receipt="final-2", player_id="p-2", stat="rebounds"))
    assert win["result"] == "WIN" and replay["status"] == "IDEMPOTENT_REPLAY"
    assert push["result"] == "PUSH"
    assert ledger.grade_slip(db, "slip-1")["result"] == "PLATFORM_SETTLEMENT_REQUIRED"


def test_official_revision_appends_correction_instead_of_overwriting(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    first = ledger.grade_leg(db, "leg-1", official(actual="30", receipt="final-v1"))
    revised = ledger.grade_leg(db, "leg-1", official(actual="20", receipt="final-v2"))
    assert first["result"] == "WIN" and revised["result"] == "LOSS"
    assert revised["correction_of"] == first["grade_event_id"]
    assert db.execute("select count(*) from grade_events where leg_id='leg-1'").fetchone()[0] == 2
    ledger.grade_leg(db, "leg-2", official(
        actual="8", receipt="final-leg-2", player_id="p-2", stat="rebounds"))
    assert ledger.grade_slip(db, "slip-1")["result"] == "LOSS"


def test_void_and_unresolved_are_not_losses(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    void = ledger.grade_leg(db, "leg-1", official(receipt="void", settlement_status="VOID"))
    unresolved = ledger.grade_leg(db, "leg-2", official(
        receipt="pending", settlement_status="PENDING", player_id="p-2", stat="rebounds"))
    assert void["result"] == "VOID" and unresolved["result"] == "UNRESOLVED"
    assert ledger.grade_slip(db, "slip-1")["result"] == "UNRESOLVED"


def test_confirmed_losing_leg_settles_slip_despite_unresolved_peer(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    loss = ledger.grade_leg(db, "leg-1", official(actual="20", receipt="loss"))
    pending = ledger.grade_leg(db, "leg-2", official(
        receipt="pending", settlement_status="PENDING", player_id="p-2", stat="rebounds"))
    assert loss["result"] == "LOSS" and pending["result"] == "UNRESOLVED"
    assert ledger.grade_slip(db, "slip-1")["result"] == "LOSS"


def test_grade_events_are_append_only(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    ledger.grade_leg(db, "leg-1", official())
    for statement in ("update grade_events set result='LOSS'", "delete from grade_events"):
        try:
            db.execute(statement)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError(f"grade mutation allowed: {statement}")



def test_probability_price_fields_and_winners_only_label_are_preserved(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    source_slip = slip() | {"record_class": "WINNERS_ONLY"}
    source_legs = [legs()[0] | {
        "leg_price": "0.52", "combo_cost": "126.01", "combo_max_payout": "302.32",
        "probability": "0.76", "probability_lower": "0.70",
        "joint_probability": "0.54", "joint_lower": "0.50",
        "max_price": "0.60", "main_failure_path": "minutes_reduction",
        "model_version": "research-only", "input_snapshot_id": "snapshot-1",
    }]
    ledger.record_slip(db, source_slip, source_legs)
    row = db.execute(
        "select record_class from slips where slip_id='slip-1'"
    ).fetchone()
    leg = db.execute(
        "select leg_price,probability,probability_lower,joint_probability,joint_lower,"
        "max_price,main_failure_path,model_version,input_snapshot_id from legs where leg_id='leg-1'"
    ).fetchone()
    assert row["record_class"] == "WINNERS_ONLY"
    assert leg["probability_lower"] == "0.70"
    assert leg["leg_price"] == "0.52"
    assert leg["joint_lower"] == "0.50"
    assert leg["input_snapshot_id"] == "snapshot-1"

def test_duplicate_leg_and_bad_source_hash_fail_closed(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    cases = ((slip(), [legs()[0], legs()[0]]),
             (slip() | {"source_receipt_sha256": "bad"}, legs()))
    for payload, rows in cases:
        try:
            ledger.record_slip(db, payload, rows)
        except ledger.LedgerError:
            pass
        else:
            raise AssertionError("invalid record accepted")


def test_submission_proof_requires_bound_pregame_original_receipt(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    source_slip = slip()
    ledger.record_slip(db, source_slip, legs())
    proof = {
        "evidence_class": "ACTUAL_SUBMITTED",
        "proof_receipt_sha256": source_slip["source_receipt_sha256"],
        "proof_ref": "kalshi-original-position-receipt-1",
        "verified_by": "independent-review",
        "verified_at": "2026-12-23T08:00:00Z",
    }
    first = ledger.record_submission_proof(db, "slip-1", proof)
    replay = ledger.record_submission_proof(db, "slip-1", proof)
    assert first["evidence_class"] == "ACTUAL_SUBMITTED"
    assert replay["status"] == "IDEMPOTENT_REPLAY"
    assert ledger.submission_cohort_counts(db)["ACTUAL_SUBMITTED"] == 1


def test_winners_only_and_live_records_cannot_become_actual_submissions(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    winner = slip() | {"slip_id": "winner-only", "record_class": "WINNERS_ONLY"}
    ledger.record_slip(db, winner, legs()[:1])
    proof = {
        "evidence_class": "ACTUAL_SUBMITTED",
        "proof_receipt_sha256": winner["source_receipt_sha256"],
        "proof_ref": "public-winning-receipt",
        "verified_by": "independent-review",
        "verified_at": "2026-12-23T08:00:00Z",
    }
    try:
        ledger.record_submission_proof(db, "winner-only", proof)
    except ledger.LedgerError as exc:
        assert str(exc) == "WINNERS_ONLY_CANNOT_PROVE_COMPLETE_SUBMISSION"
    else:
        raise AssertionError("winner-only evidence was accepted as a submitted cohort")

    live = slip("2026-12-21T19:00:00Z") | {"slip_id": "live"}
    ledger.record_slip(db, live, legs()[:1])
    try:
        ledger.record_submission_proof(db, "live", proof | {
            "proof_receipt_sha256": live["source_receipt_sha256"]
        })
    except ledger.LedgerError as exc:
        assert str(exc) == "ACTUAL_SUBMISSION_NOT_PREGAME"
    else:
        raise AssertionError("live record was accepted as a pregame submission")


def test_submission_proof_rejects_receipt_mismatch_and_is_append_only(tmp_path):
    db = ledger.connect(tmp_path / "picks.sqlite")
    ledger.record_slip(db, slip(), legs())
    proof = {
        "evidence_class": "ACTUAL_SUBMITTED",
        "proof_receipt_sha256": h("different-receipt"),
        "proof_ref": "kalshi-original-position-receipt-1",
        "verified_by": "independent-review",
        "verified_at": "2026-12-23T08:00:00Z",
    }
    try:
        ledger.record_submission_proof(db, "slip-1", proof)
    except ledger.LedgerError as exc:
        assert str(exc) == "SUBMISSION_PROOF_RECEIPT_MISMATCH"
    else:
        raise AssertionError("mismatched submission proof accepted")
    valid = proof | {"proof_receipt_sha256": slip()["source_receipt_sha256"]}
    ledger.record_submission_proof(db, "slip-1", valid)
    try:
        db.execute("update submission_proofs set evidence_class='PUBLIC_WINNERS_ONLY'")
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("submission proof mutation allowed")
