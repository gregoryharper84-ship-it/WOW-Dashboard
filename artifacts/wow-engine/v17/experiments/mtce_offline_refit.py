"""Bounded offline refit adapter for the existing model-improvement experiment lane.

No scheduler, source acquisition, serving registry or automatic promotion.
Input bytes must be exported by the existing authorized evidence owner; a
matching digest is integrity, NOT independent provenance or source permission.
"""
from __future__ import annotations

import hashlib
import fcntl
import stat
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from v17.refit_scheduler import SCHEMA_VERSION, RefitEvidenceError, build_recalibration_candidate

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 5000
MAX_RECEIPT_BYTES = 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
SHA40 = re.compile(r"[0-9a-f]{40}")


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _json(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _instant(value):
    if not isinstance(value, str):
        raise ValueError("timestamp required")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("timezone required")
    return result.astimezone(timezone.utc)


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _receipt(status, blocker=None, **fields):
    return {"schema": "WOW_MTCE_OFFLINE_REFIT_V2", "status": status,
            "blocker": blocker, **fields, "authority": "ADVISORY_ONLY",
            "can_execute": False, "probability_publishable": False,
            "automatic_promotion": False, "automatic_certification": False,
            "production_parameters_changed": False,
            "independent_source_attestation": "NOT_PERFORMED",
            "terminal_authority": "V17_TERMINAL_REDUCER"}


def _persist(path, data):
    # Publish only complete bytes, never overwrite a conflicting receipt.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".refit-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_symlink() or path.stat().st_size != len(data) or path.read_bytes() != data:
                raise ValueError("conflicting receipt")
            return "REUSED"
        return "WRITTEN"
    finally:
        os.unlink(temporary)


def run_experiment(snapshot: bytes, expected_sha256: str, code_sha: str, output_dir: Path):
    """Fit one exact binary cohort from a bounded, frozen research export.

    The caller remains responsible for authentic source receipts, rights and
    canonical thesis construction. No production-readiness inference is allowed.
    The existing refit engine enforces its event-grouped sample floors.
    """
    if (not isinstance(snapshot, bytes) or len(snapshot) > MAX_BYTES
            or not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256)
            or _digest(snapshot) != expected_sha256
            or not isinstance(code_sha, str) or not SHA40.fullmatch(code_sha)):
        return _receipt("BLOCKED", "EXPORT_INTEGRITY_INVALID")
    try:
        payload = json.loads(snapshot, object_pairs_hook=_unique_object,
                             parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")))
        proposal, rows = payload["proposal"], payload["rows"]
        cutoff = _instant(payload["export_as_of"])
        if (not isinstance(proposal, dict) or not isinstance(rows, list)
                or not 1 <= len(rows) <= MAX_ROWS
                or proposal.get("authority") != "ADVISORY_ONLY"
                or proposal.get("automatic_certification") is not False
                or proposal.get("probability_publishable") is not False
                or proposal.get("shadow_required") is not True
                or proposal.get("requested_lifecycle_state") != "CANDIDATE"):
            raise ValueError("invalid export")
        theses = set()
        artifacts = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid row")
            thesis = row["canonical_thesis_id"]
            if not isinstance(thesis, str) or not thesis.strip() or thesis in theses:
                raise ValueError("duplicate or missing canonical thesis")
            theses.add(thesis)
            digests = tuple(row[k] for k in (
                "model_artifact_sha256", "calibrator_sha256",
                "feature_snapshot_sha256", "source_snapshot_sha256",
                "settlement_receipt_sha256"))
            if any(not isinstance(d, str) or not SHA256.fullmatch(d) for d in digests):
                raise ValueError("missing lineage")
            artifacts.add(digests[:2])
            start = _instant(row["event_start_time"])
            if (start != _instant(row["official_event_start_time"])
                    or not _instant(row["feature_available_at"]) <= _instant(row["model_timestamp"]) < start
                    or not start < _instant(row["settlement_timestamp"]) <= cutoff
                    or row.get("source_rights_verified") is not True
                    or row.get("can_execute") is not False):
                raise ValueError("invalid source or chronology")
        if len(artifacts) != 1:
            raise ValueError("mixed artifact versions")
        if (proposal.get("proposal_type") != "RECALIBRATION_CHALLENGER"
                or proposal.get("automatic_promotion") is not False
                or proposal.get("can_execute") is not False):
            raise ValueError("unsafe proposal")
        # Request identity is knowable BEFORE fitting; versioned separately from
        # the native candidate identity. Byte-identical exports only, no fuzzy reuse.
        identity = _digest(_json(["WOW_MTCE_OFFLINE_REFIT_V2", expected_sha256, code_sha]))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return _receipt("BLOCKED", "EXPORT_EVIDENCE_INVALID")

    # Existing authorized experiment worker owns this private directory.
    # Advisory flock on the directory serializes cooperative local invocations;
    # this is NOT a distributed writer lease or external receipt attestation.
    directory = Path(output_dir)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return _receipt("BLOCKED", "RECEIPT_PERSISTENCE_FAILED", receipt_id=identity)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _receipt("BLOCKED", "REFIT_LOCAL_WORKER_BUSY", receipt_id=identity)
        path = directory / (identity + ".json")
        try:
            receipt, data = _read_cached(path, identity, expected_sha256, code_sha,
                                         proposal, len(theses))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return _receipt("BLOCKED", "RECEIPT_PERSISTENCE_FAILED", receipt_id=identity)
        else:
            return {**receipt, "persistence": "REUSED", "receipt_sha256": _digest(data)}
        try:
            candidate = build_recalibration_candidate(proposal, rows)
            if not _valid_candidate(candidate, proposal):
                raise ValueError("unsafe candidate")
            receipt = _receipt("CANDIDATE_DIAGNOSTIC_FITTED", receipt_id=identity,
                               export_sha256=expected_sha256, training_code_sha=code_sha,
                               canonical_thesis_n=len(theses), candidate=candidate,
                               candidate_sha256=_digest(_json(candidate)))
            data = _json(receipt)
        except RefitEvidenceError as exc:
            return _receipt("BLOCKED", exc.code)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return _receipt("BLOCKED", "EXPORT_EVIDENCE_INVALID")
        try:
            disposition = _persist(path, data)
            os.fsync(fd)
        except (OSError, ValueError):
            return _receipt("BLOCKED", "RECEIPT_PERSISTENCE_FAILED", receipt_id=identity)
        return {**receipt, "persistence": disposition, "receipt_sha256": _digest(data)}
    except OSError:
        return _receipt("BLOCKED", "RECEIPT_PERSISTENCE_FAILED", receipt_id=identity)
    finally:
        os.close(fd)


def _valid_candidate(candidate, proposal):
    return (isinstance(candidate, dict)
            and candidate.get("schema_version") == SCHEMA_VERSION
            and candidate.get("status") == "RETROSPECTIVE_DIAGNOSTIC_ONLY"
            and candidate.get("proposal_id") == proposal.get("proposal_id")
            and candidate.get("target_key") == proposal.get("target_key")
            and isinstance(candidate.get("candidate_id"), str)
            and SHA256.fullmatch(candidate["candidate_id"]) is not None
            and candidate.get("authority") == "ADVISORY_ONLY"
            and candidate.get("terminal_authority") == "V17_TERMINAL_REDUCER"
            and candidate.get("prospective_holdout_required") is True
            and all(candidate.get(key) is False for key in (
                "can_execute", "automatic_promotion", "automatic_certification",
                "probability_publishable", "eligible_for_governed_review",
                "certification_replay_pass", "model_parameters_changed")))


def _read_cached(path, identity, export_sha, code_sha, proposal, n):
    # Only a regular file in the worker-owned receipt directory is accepted.
    # A checksum is local integrity evidence, not independent authenticity.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        meta = os.fstat(handle.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_RECEIPT_BYTES:
            raise ValueError("invalid receipt file")
        data = handle.read(MAX_RECEIPT_BYTES + 1)
    if len(data) > MAX_RECEIPT_BYTES:
        raise ValueError("receipt too large")
    result = json.loads(data, object_pairs_hook=_unique_object)
    candidate = result["candidate"]
    expected = _receipt("CANDIDATE_DIAGNOSTIC_FITTED", receipt_id=identity,
                        export_sha256=export_sha, training_code_sha=code_sha,
                        canonical_thesis_n=n, candidate=candidate,
                        candidate_sha256=_digest(_json(candidate)))
    if not _valid_candidate(candidate, proposal) or data != _json(expected):
        raise ValueError("receipt binding or safety mismatch")
    return expected, data
