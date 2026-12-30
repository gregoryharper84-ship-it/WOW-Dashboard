"""Research-only append-only pick ledger and deterministic official-stat grader.

Stores minimized, rights-approved pick facts only. No Discord client, network
access, model-scoring path, wager execution, or production database integration.
WOW fitted forecasts remain in their existing V17 immutable prediction/outcome
lanes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping

CAN_EXECUTE = False
_RAW_SOURCE_FIELDS = frozenset({
    "raw_text", "message_text", "screenshot", "attachment_url", "channel_url",
    "discord_message_id", "username", "author_name", "reaction_text",
})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class LedgerError(ValueError):
    """Invalid or conflicting immutable ledger operation."""


def _utc(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise LedgerError("INVALID_TIMESTAMP") from exc
    if parsed.tzinfo is None:
        raise LedgerError("TIMEZONE_REQUIRED")
    return parsed.astimezone(timezone.utc).isoformat()


def _canonical_hash(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _decimal(value: Any, code: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise LedgerError(code) from exc
    if not number.is_finite():
        raise LedgerError(code)
    return number


def connect(path: str | Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), timeout=10, isolation_level="IMMEDIATE")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS slips (
            slip_id TEXT PRIMARY KEY,
            source TEXT NOT NULL CHECK(source IN ('WOW','ELITE')),
            source_receipt_sha256 TEXT NOT NULL CHECK(length(source_receipt_sha256)=64),
            rights_attestation_ref TEXT,
            captured_at_utc TEXT NOT NULL,
            event_start_utc TEXT NOT NULL,
            timing_class TEXT NOT NULL CHECK(timing_class IN ('PREGAME','LIVE')),
            platform TEXT NOT NULL,
            record_class TEXT NOT NULL DEFAULT 'STANDARD' CHECK(record_class IN ('STANDARD','WINNERS_ONLY')),
            created_at_utc TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS legs (
            leg_id TEXT PRIMARY KEY,
            slip_id TEXT NOT NULL REFERENCES slips(slip_id),
            event_id TEXT NOT NULL,
            player_id TEXT NOT NULL,
            player_name TEXT NOT NULL,
            team TEXT,
            sport TEXT NOT NULL,
            market TEXT NOT NULL,
            stat TEXT NOT NULL,
            threshold TEXT NOT NULL,
            side TEXT NOT NULL CHECK(side IN ('MORE','LESS')),
            offer_id TEXT,
            leg_price TEXT,
            combo_cost TEXT,
            combo_max_payout TEXT,
            probability TEXT,
            probability_lower TEXT,
            joint_probability TEXT,
            joint_lower TEXT,
            max_price TEXT,
            main_failure_path TEXT,
            model_version TEXT,
            input_snapshot_id TEXT,
            missing_reason TEXT,
            created_at_utc TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS grade_events (
            grade_event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            leg_id TEXT NOT NULL REFERENCES legs(leg_id),
            official_receipt_sha256 TEXT NOT NULL CHECK(length(official_receipt_sha256)=64),
            grading_source TEXT NOT NULL,
            official_event_id TEXT NOT NULL,
            official_player_id TEXT NOT NULL,
            official_stat TEXT NOT NULL,
            actual_value TEXT,
            result TEXT NOT NULL CHECK(result IN ('WIN','LOSS','PUSH','VOID','UNRESOLVED')),
            graded_at_utc TEXT NOT NULL,
            correction_of INTEGER REFERENCES grade_events(grade_event_id),
            UNIQUE(leg_id, official_receipt_sha256)
        );
        CREATE TABLE IF NOT EXISTS submission_proofs (
            slip_id TEXT PRIMARY KEY REFERENCES slips(slip_id),
            evidence_class TEXT NOT NULL CHECK(evidence_class IN (
                'ACTUAL_SUBMITTED','PUBLIC_WINNERS_ONLY','UNVERIFIED_POST_OR_RECAP'
            )),
            proof_receipt_sha256 TEXT,
            proof_ref TEXT,
            verified_by TEXT,
            verified_at_utc TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS submission_proofs_no_update BEFORE UPDATE ON submission_proofs
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_SUBMISSION_PROOF'); END;
        CREATE TRIGGER IF NOT EXISTS submission_proofs_no_delete BEFORE DELETE ON submission_proofs
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_SUBMISSION_PROOF'); END;
        CREATE TRIGGER IF NOT EXISTS slips_no_update BEFORE UPDATE ON slips
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_PICK_RECORD'); END;
        CREATE TRIGGER IF NOT EXISTS slips_no_delete BEFORE DELETE ON slips
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_PICK_RECORD'); END;
        CREATE TRIGGER IF NOT EXISTS legs_no_update BEFORE UPDATE ON legs
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_PICK_RECORD'); END;
        CREATE TRIGGER IF NOT EXISTS legs_no_delete BEFORE DELETE ON legs
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_PICK_RECORD'); END;
        CREATE TRIGGER IF NOT EXISTS grades_no_update BEFORE UPDATE ON grade_events
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_GRADE_EVENT'); END;
        CREATE TRIGGER IF NOT EXISTS grades_no_delete BEFORE DELETE ON grade_events
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_GRADE_EVENT'); END;
        CREATE INDEX IF NOT EXISTS legs_by_slip ON legs(slip_id);
        CREATE INDEX IF NOT EXISTS grades_by_leg ON grade_events(leg_id, grade_event_id);
    """)
    return db


def record_slip(db: sqlite3.Connection, slip: Mapping[str, Any],
                legs: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Append one minimized slip and its legs; exact repeats are idempotent."""
    forbidden = _RAW_SOURCE_FIELDS.intersection(slip)
    if forbidden or any(_RAW_SOURCE_FIELDS.intersection(leg) for leg in legs):
        raise LedgerError("RAW_PRIVATE_SOURCE_CONTENT_FORBIDDEN")
    required = ("slip_id", "source", "source_receipt_sha256", "captured_at", "event_start", "platform")
    if any(slip.get(key) in (None, "") for key in required):
        raise LedgerError("SLIP_IDENTITY_INCOMPLETE")
    source = str(slip["source"]).upper()
    if source not in {"WOW", "ELITE"}:
        raise LedgerError("SOURCE_UNSUPPORTED")
    receipt_hash = str(slip["source_receipt_sha256"])
    if source == "ELITE" and (slip.get("rights_approved") is not True
                              or not slip.get("rights_attestation_ref")):
        raise LedgerError("SOURCE_CAPTURE_RIGHTS_NOT_ATTESTED")
    if not _SHA256.fullmatch(receipt_hash):
        raise LedgerError("SOURCE_RECEIPT_HASH_INVALID")
    captured, event_start = _utc(str(slip["captured_at"])), _utc(str(slip["event_start"]))
    timing = "PREGAME" if captured < event_start else "LIVE"
    if not legs:
        raise LedgerError("SLIP_HAS_NO_LEGS")
    now = datetime.now(timezone.utc).isoformat()
    clean_slip = {
        "slip_id": str(slip["slip_id"]), "source": source,
        "source_receipt_sha256": receipt_hash,
        "rights_attestation_ref": slip.get("rights_attestation_ref"),
        "captured_at_utc": captured, "event_start_utc": event_start,
        "timing_class": timing, "platform": str(slip["platform"]),
        "record_class": str(slip.get("record_class", "STANDARD")).upper(),
    }
    if clean_slip["record_class"] not in {"STANDARD", "WINNERS_ONLY"}:
        raise LedgerError("RECORD_CLASS_INVALID")
    slip_hash = _canonical_hash(clean_slip)
    clean_legs = []
    for raw in legs:
        required_leg = ("leg_id", "event_id", "player_id", "player_name", "sport",
                        "market", "stat", "threshold", "side")
        if any(raw.get(key) in (None, "") for key in required_leg):
            raise LedgerError("LEG_IDENTITY_INCOMPLETE")
        side = str(raw["side"]).upper()
        if side not in {"MORE", "LESS"}:
            raise LedgerError("SIDE_INVALID")
        threshold = _decimal(raw["threshold"], "THRESHOLD_INVALID")
        clean = {key: (str(raw[key]) if raw.get(key) is not None else None) for key in (
            "leg_id", "event_id", "player_id", "player_name", "team", "sport",
            "market", "stat", "offer_id", "leg_price", "combo_cost", "combo_max_payout",
            "probability", "probability_lower", "joint_probability", "joint_lower", "max_price",
            "main_failure_path", "model_version", "input_snapshot_id", "missing_reason"
        )}
        clean.update({"threshold": str(threshold), "side": side})
        clean_legs.append((clean, _canonical_hash(clean)))
    if len({row[0]["leg_id"] for row in clean_legs}) != len(clean_legs):
        raise LedgerError("DUPLICATE_LEG_ID")
    try:
        with db:
            existing = db.execute(
                "SELECT payload_sha256 FROM slips WHERE slip_id=?", (clean_slip["slip_id"],)
            ).fetchone()
            if existing:
                if existing["payload_sha256"] != slip_hash:
                    raise LedgerError("IMMUTABLE_SLIP_CONFLICT")
                existing_leg_n = db.execute(
                    "SELECT COUNT(*) FROM legs WHERE slip_id=?", (clean_slip["slip_id"],)
                ).fetchone()[0]
                if existing_leg_n != len(clean_legs):
                    raise LedgerError("IMMUTABLE_LEG_SET_CONFLICT")
                for leg, leg_hash in clean_legs:
                    row = db.execute(
                        "SELECT payload_sha256,slip_id FROM legs WHERE leg_id=?", (leg["leg_id"],)
                    ).fetchone()
                    if not row or row["slip_id"] != clean_slip["slip_id"] or row["payload_sha256"] != leg_hash:
                        raise LedgerError("IMMUTABLE_LEG_CONFLICT")
                return {"status": "IDEMPOTENT_REPLAY", "slip_id": clean_slip["slip_id"],
                        "legs_n": len(clean_legs), "timing_class": timing, "can_execute": False}
            db.execute("""INSERT INTO slips (
                slip_id,source,source_receipt_sha256,rights_attestation_ref,captured_at_utc,
                event_start_utc,timing_class,platform,record_class,created_at_utc,payload_sha256
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (
                clean_slip["slip_id"], source, receipt_hash, clean_slip["rights_attestation_ref"],
                captured, event_start, timing, clean_slip["platform"], clean_slip["record_class"],
                now, slip_hash
            ))
            for leg, leg_hash in clean_legs:
                db.execute("""INSERT INTO legs (
                    leg_id,slip_id,event_id,player_id,player_name,team,sport,market,stat,
                    threshold,side,offer_id,leg_price,combo_cost,combo_max_payout,
                    probability,probability_lower,joint_probability,joint_lower,max_price,
                    main_failure_path,model_version,input_snapshot_id,missing_reason,
                    created_at_utc,payload_sha256
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    leg["leg_id"], clean_slip["slip_id"], leg["event_id"], leg["player_id"],
                    leg["player_name"], leg["team"], leg["sport"], leg["market"], leg["stat"],
                    leg["threshold"], leg["side"], leg["offer_id"], leg["leg_price"],
                    leg["combo_cost"], leg["combo_max_payout"], leg["probability"],
                    leg["probability_lower"], leg["joint_probability"], leg["joint_lower"],
                    leg["max_price"], leg["main_failure_path"], leg["model_version"],
                    leg["input_snapshot_id"], leg["missing_reason"], now, leg_hash
                ))
    except sqlite3.IntegrityError as exc:
        raise LedgerError("IMMUTABLE_RECORD_CONFLICT") from exc
    return {"status": "APPENDED", "slip_id": clean_slip["slip_id"], "legs_n": len(clean_legs),
            "timing_class": timing, "can_execute": False}


def grade_leg(db: sqlite3.Connection, leg_id: str, official: Mapping[str, Any]) -> dict[str, Any]:
    """Append an exact-identity official grade; revised receipts append corrections."""
    required = ("official_receipt_sha256", "grading_source", "event_id", "player_id", "stat", "graded_at")
    if any(official.get(key) in (None, "") for key in required):
        raise LedgerError("OFFICIAL_GRADE_EVIDENCE_INCOMPLETE")
    receipt = str(official["official_receipt_sha256"])
    if not _SHA256.fullmatch(receipt):
        raise LedgerError("OFFICIAL_RECEIPT_HASH_INVALID")
    leg = db.execute("SELECT * FROM legs WHERE leg_id=?", (leg_id,)).fetchone()
    if not leg:
        raise LedgerError("LEG_NOT_FOUND")
    if (str(official["event_id"]) != leg["event_id"]
            or str(official["player_id"]) != leg["player_id"]
            or str(official["stat"]).casefold() != leg["stat"].casefold()):
        raise LedgerError("OFFICIAL_GRADE_IDENTITY_MISMATCH")
    existing = db.execute(
        "SELECT grade_event_id,result FROM grade_events WHERE leg_id=? AND official_receipt_sha256=?",
        (leg_id, receipt)
    ).fetchone()
    if existing:
        return {"status": "IDEMPOTENT_REPLAY", "grade_event_id": existing["grade_event_id"],
                "result": existing["result"], "can_execute": False}
    status = str(official.get("settlement_status", "FINAL")).upper()
    actual = None
    if status in {"VOID", "CANCELLED", "CANCELED"}:
        result = "VOID"
    elif status != "FINAL":
        result = "UNRESOLVED"
    else:
        actual = _decimal(official.get("actual_value"), "OFFICIAL_VALUE_INVALID")
        threshold = Decimal(leg["threshold"])
        result = ("PUSH" if actual == threshold else
                  "WIN" if ((actual > threshold) == (leg["side"] == "MORE")) else "LOSS")
    prior = db.execute(
        "SELECT grade_event_id FROM grade_events WHERE leg_id=? ORDER BY grade_event_id DESC LIMIT 1",
        (leg_id,)
    ).fetchone()
    with db:
        cur = db.execute("""INSERT INTO grade_events
            (leg_id,official_receipt_sha256,grading_source,official_event_id,official_player_id,
             official_stat,actual_value,result,graded_at_utc,correction_of)
            VALUES (?,?,?,?,?,?,?,?,?,?)""", (
            leg_id, receipt, str(official["grading_source"]), str(official["event_id"]),
            str(official["player_id"]), str(official["stat"]),
            str(actual) if actual is not None else None, result,
            _utc(str(official["graded_at"])), prior["grade_event_id"] if prior else None
        ))
    return {"status": "APPENDED", "grade_event_id": cur.lastrowid, "result": result,
            "correction_of": prior["grade_event_id"] if prior else None, "can_execute": False}


def grade_slip(db: sqlite3.Connection, slip_id: str) -> dict[str, Any]:
    """Summarize leg grades without guessing platform-specific combo void/push rules."""
    rows = db.execute("""SELECT l.leg_id,g.result FROM legs l LEFT JOIN
        (SELECT a.* FROM grade_events a JOIN
         (SELECT leg_id,MAX(grade_event_id) id FROM grade_events GROUP BY leg_id) b
         ON b.id=a.grade_event_id) g ON g.leg_id=l.leg_id
        WHERE l.slip_id=? ORDER BY l.leg_id""", (slip_id,)).fetchall()
    if not rows:
        raise LedgerError("SLIP_NOT_FOUND")
    results = [row["result"] for row in rows]
    # One confirmed losing leg is sufficient to settle the combo as a loss,
    # even if another leg's official result is still unresolved.
    if any(result == "LOSS" for result in results):
        slip_result = "LOSS"
    elif any(result is None or result == "UNRESOLVED" for result in results):
        slip_result = "UNRESOLVED"
    elif all(result == "WIN" for result in results):
        slip_result = "WIN"
    else:
        slip_result = "PLATFORM_SETTLEMENT_REQUIRED"
    return {"slip_id": slip_id, "legs_n": len(rows), "leg_results": results,
            "result": slip_result, "can_execute": False}


def record_submission_proof(db: sqlite3.Connection, slip_id: str,
                            proof: Mapping[str, Any]) -> dict[str, Any]:
    """Append an auditable classification; only a bound pregame receipt proves submission.

    Public winner screenshots and recaps remain separate classes. PropsMadness
    candidates and retrospective selections are not Elite slips and must remain
    in their own research datasets, never be inserted as actual submissions.
    """
    allowed = {"ACTUAL_SUBMITTED", "PUBLIC_WINNERS_ONLY", "UNVERIFIED_POST_OR_RECAP"}
    evidence_class = str(proof.get("evidence_class") or "").upper()
    if evidence_class not in allowed:
        raise LedgerError("SUBMISSION_EVIDENCE_CLASS_INVALID")
    slip = db.execute("SELECT * FROM slips WHERE slip_id=?", (str(slip_id),)).fetchone()
    if not slip:
        raise LedgerError("SLIP_NOT_FOUND")
    proof_hash = proof.get("proof_receipt_sha256")
    proof_ref = str(proof.get("proof_ref") or "").strip()
    verified_by = str(proof.get("verified_by") or "").strip()
    verified_at = _utc(str(proof.get("verified_at") or ""))
    if evidence_class == "ACTUAL_SUBMITTED":
        if slip["source"] != "ELITE":
            raise LedgerError("ACTUAL_SUBMISSION_SOURCE_NOT_ELITE")
        if slip["timing_class"] != "PREGAME":
            raise LedgerError("ACTUAL_SUBMISSION_NOT_PREGAME")
        if slip["record_class"] == "WINNERS_ONLY":
            raise LedgerError("WINNERS_ONLY_CANNOT_PROVE_COMPLETE_SUBMISSION")
        if not _SHA256.fullmatch(str(proof_hash or "")):
            raise LedgerError("SUBMISSION_PROOF_HASH_INVALID")
        if str(proof_hash) != slip["source_receipt_sha256"]:
            raise LedgerError("SUBMISSION_PROOF_RECEIPT_MISMATCH")
        if not proof_ref or not verified_by:
            raise LedgerError("SUBMISSION_PROOF_ATTESTATION_INCOMPLETE")
    else:
        # Non-submission evidence is still retained with its own explicit class.
        if proof_hash is not None and not _SHA256.fullmatch(str(proof_hash)):
            raise LedgerError("SUBMISSION_PROOF_HASH_INVALID")
    payload = {
        "slip_id": str(slip_id), "evidence_class": evidence_class,
        "proof_receipt_sha256": str(proof_hash) if proof_hash else None,
        "proof_ref": proof_ref or None, "verified_by": verified_by or None,
        "verified_at_utc": verified_at,
    }
    digest = _canonical_hash(payload)
    existing = db.execute(
        "SELECT payload_sha256 FROM submission_proofs WHERE slip_id=?", (str(slip_id),)
    ).fetchone()
    if existing:
        if existing["payload_sha256"] != digest:
            raise LedgerError("IMMUTABLE_SUBMISSION_PROOF_CONFLICT")
        return {"status": "IDEMPOTENT_REPLAY", "slip_id": str(slip_id),
                "evidence_class": evidence_class, "can_execute": False}
    with db:
        db.execute("""INSERT INTO submission_proofs
            (slip_id,evidence_class,proof_receipt_sha256,proof_ref,verified_by,
             verified_at_utc,payload_sha256) VALUES (?,?,?,?,?,?,?)""",
            (payload["slip_id"], evidence_class, payload["proof_receipt_sha256"],
             payload["proof_ref"], payload["verified_by"], verified_at, digest))
    return {"status": "APPENDED", "slip_id": str(slip_id),
            "evidence_class": evidence_class, "can_execute": False}


def submission_cohort_counts(db: sqlite3.Connection) -> dict[str, int]:
    """Count Elite source classes without promoting unclassified rows to submissions."""
    counts = {
        "ACTUAL_SUBMITTED": 0,
        "PUBLIC_WINNERS_ONLY": 0,
        "UNVERIFIED_POST_OR_RECAP": 0,
        "UNCLASSIFIED": 0,
        "CAN_EXECUTE": 0,
    }
    rows = db.execute("""SELECT s.slip_id,p.evidence_class
        FROM slips s LEFT JOIN submission_proofs p ON p.slip_id=s.slip_id
        WHERE s.source='ELITE'""").fetchall()
    for row in rows:
        key = row["evidence_class"] or "UNCLASSIFIED"
        counts[key] = counts.get(key, 0) + 1
    return counts
