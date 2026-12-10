import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping


REQUIRED_LINE_EVAL_MODE = "real_closing_lines"
_TRAINING_READY_DIR = Path("datasets") / "wow_training_ready"


@dataclass(frozen=True)
class SourceProvenanceVerification:
    """Trusted server-side verification receipt; artifact-authored status strings are never authority."""

    verified: bool
    verifier_id: str
    receipt_id: str
    source_capture_attestation_id: str
    rights_approval_id: str
    training_use_authorized: bool
    production_use_authorized: bool
    unresolved_upstream_rights: bool
    offer_settlement_manifest_sha256: str
    offer_count: int
    settlement_count: int
    source_run_id: str
    source_parquet_sha256: str
    source_provenance_payload_sha256: str
    source_snapshot_sha256: str
    feature_payload_sha256: str
    captured_at_utc: str
    event_start_time_utc: str
    verified_at_utc: str


SourceProvenanceVerifier = Callable[
    [str, Mapping[str, Any], str, str], SourceProvenanceVerification
]


def _aware_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def source_provenance_verification_errors(
    sport: str,
    verification: object,
    raw_provenance: Mapping[str, Any],
    source_run_id: str,
    source_parquet_sha256: str,
) -> list[str]:
    """Validate a trusted verifier result and bind it to the exact feeder receipt and Parquet."""
    errors: list[str] = []
    if not isinstance(verification, SourceProvenanceVerification):
        return ["trusted verifier did not return SourceProvenanceVerification"]
    if verification.verified is not True:
        errors.append("trusted verifier did not authenticate source provenance")
    for field_name in (
        "verifier_id", "receipt_id", "source_capture_attestation_id",
        "rights_approval_id", "source_run_id", "source_parquet_sha256",
        "source_provenance_payload_sha256", "source_snapshot_sha256",
        "feature_payload_sha256", "offer_settlement_manifest_sha256",
    ):
        if not _nonempty_str(getattr(verification, field_name, None)):
            errors.append(f"trusted verifier receipt missing {field_name}")
    if verification.training_use_authorized is not True:
        errors.append("source rights do not authorize model training")
    if verification.production_use_authorized is not True:
        errors.append("source rights do not authorize production use")
    if verification.unresolved_upstream_rights is not False:
        errors.append("source rights have unresolved upstream rights")
    if not isinstance(verification.offer_count, int) or verification.offer_count < 1:
        errors.append("offer_settlement_manifest has no verified offer records")
    if not isinstance(verification.settlement_count, int) or verification.settlement_count < 1:
        errors.append("offer_settlement_manifest has no verified settlement records")
    for field_name in (
        "source_parquet_sha256", "source_provenance_payload_sha256",
        "source_snapshot_sha256", "feature_payload_sha256",
        "offer_settlement_manifest_sha256",
    ):
        value = getattr(verification, field_name, None)
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            errors.append(f"trusted verifier receipt has invalid {field_name}")
    if verification.source_run_id != source_run_id:
        errors.append("trusted verifier receipt source_run_id does not match artifact")
    if verification.source_parquet_sha256 != source_parquet_sha256:
        errors.append("trusted verifier receipt source_parquet_sha256 does not match artifact")
    raw_digest = hashlib.sha256(
        json.dumps(dict(raw_provenance), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if verification.source_provenance_payload_sha256 != raw_digest:
        errors.append("trusted verifier receipt does not bind the feeder source_provenance payload")
    captured = _aware_timestamp(verification.captured_at_utc)
    event_start = _aware_timestamp(verification.event_start_time_utc)
    verified_at = _aware_timestamp(verification.verified_at_utc)
    if captured is None or event_start is None or captured.astimezone(timezone.utc) >= event_start.astimezone(timezone.utc):
        errors.append("source capture must be timezone-aware and strictly pre-event")
    if verified_at is None:
        errors.append("trusted verification timestamp must be timezone-aware")
    return errors




@dataclass(frozen=True)
class EvidenceVerificationReport:
    producer_id: str
    enrolled: bool
    status_code: str  # "ENROLLED_VERIFIED" | "PRODUCER_NOT_ENROLLED" | "EVIDENCE_CHECKSUM_MISMATCH" | "GOVERNANCE_VIOLATION"
    can_execute: bool
    terminal_authority: str
    verified_markets: dict[str, list[str]]
    held_markets: dict[str, list[str]]
    errors: list[str]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_source_provenance(
    sport: str,
    art: dict[str, Any],
    feeder_provenance: dict[str, Any] | None,
    verifier: SourceProvenanceVerifier | None,
    errors: list[str],
) -> None:
    """Revalidate feeder provenance through a trusted server-side capture/rights verifier."""
    code = "OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED"
    if not isinstance(feeder_provenance, dict):
        errors.append(f"[{sport}] {code}: feeder receipt lacks source_provenance.")
        return
    if verifier is None:
        errors.append(f"[{sport}] {code}: trusted source-capture/rights verifier is unavailable.")
        return
    try:
        verification = verifier(
            sport,
            feeder_provenance,
            str(art.get("source_run_id") or ""),
            str(art.get("source_parquet_sha256") or ""),
        )
    except Exception as exc:
        errors.append(f"[{sport}] {code}: trusted verifier failed ({type(exc).__name__}).")
        return
    reasons = source_provenance_verification_errors(
        sport,
        verification,
        feeder_provenance,
        str(art.get("source_run_id") or ""),
        str(art.get("source_parquet_sha256") or ""),
    )
    if reasons:
        errors.extend(f"[{sport}] {code}: {reason}." for reason in reasons)
        return
    if art.get("source_provenance") != asdict(verification):
        errors.append(f"[{sport}] {code}: artifact provenance receipt does not match trusted verifier readback.")



def _validate_certified_line_modes(
    sport: str,
    markets: dict[str, Any],
    errors: list[str],
) -> None:
    """Every gate_passed=true market must be real_closing_lines — never pseudo."""
    for market, cfg in markets.items():
        if not cfg.get("gate_passed"):
            continue
        metrics = cfg.get("holdout_metrics") if isinstance(cfg, dict) else None
        mode = metrics.get("line_eval_mode") if isinstance(metrics, dict) else None
        if mode != REQUIRED_LINE_EVAL_MODE:
            errors.append(
                f"[{sport}/{market}] gate_passed requires line_eval_mode="
                f"{REQUIRED_LINE_EVAL_MODE!r}; got {mode!r} (pseudo/diagnostic lines are not enrollable)."
            )


def _verify_source_parquet_and_feeder_receipt(
    *,
    sport: str,
    art: dict[str, Any],
    repo_root: Path,
    errors: list[str],
    verify_hashes: bool = True,
) -> dict[str, Any] | None:
    run_id = art.get("source_run_id")
    if not _nonempty_str(run_id):
        errors.append(f"[{sport}] source_run_id missing; cannot verify training Parquet/receipt.")
        return None

    train_dir = repo_root / _TRAINING_READY_DIR
    pq_path = train_dir / f"wow_{sport}_train_{run_id}.parquet"
    receipt_path = train_dir / f"feeder_receipt_{run_id}.json"
    actual_pq_sha: str | None = None
    declared_pq_sha = art.get("source_parquet_sha256")

    if verify_hashes:
        if not pq_path.exists():
            errors.append(f"[{sport}] Source training Parquet missing: {pq_path}")
            return None
        actual_pq_sha = _sha256(pq_path)
        if actual_pq_sha != declared_pq_sha:
            errors.append(f"[{sport}] Source Parquet SHA-256 mismatch: {pq_path.name}")
            return None

    if not receipt_path.exists():
        errors.append(f"[{sport}] Feeder receipt missing: {receipt_path}")
        return None
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"[{sport}] Feeder receipt unreadable: {type(exc).__name__}")
        return None
    if not isinstance(receipt, dict) or receipt.get("run_id") != run_id:
        errors.append(f"[{sport}] Feeder receipt run_id does not match artifact source_run_id.")
        return None

    outputs = receipt.get("outputs")
    sport_out = outputs.get(sport) if isinstance(outputs, dict) else None
    if not isinstance(sport_out, dict):
        errors.append(f"[{sport}] Feeder receipt lacks sport output.")
        return None
    receipt_sha = sport_out.get("sha256")
    if receipt_sha != declared_pq_sha or (actual_pq_sha is not None and receipt_sha != actual_pq_sha):
        errors.append(
            f"[{sport}] Feeder receipt SHA-256 does not match artifact/source Parquet "
            f"(receipt={receipt_sha!r}, artifact={declared_pq_sha!r}, file={actual_pq_sha!r})."
        )
    raw_provenance = sport_out.get("source_provenance")
    if not isinstance(raw_provenance, dict):
        errors.append(
            f"[{sport}] OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED: feeder receipt source_provenance is missing."
        )
        return None
    return raw_provenance



def verify_v17_producer_enrollment(
    manifest_path: Path,
    repo_root: Path,
    expected_producer_id: str = "wow_offline_calibrator_v3",
    verify_source_parquets: bool = True,
    source_provenance_verifier: SourceProvenanceVerifier | None = None,
) -> EvidenceVerificationReport:
    errors: list[str] = []
    verified_markets: dict[str, list[str]] = {}
    held_markets: dict[str, list[str]] = {}

    if not manifest_path.exists():
        return EvidenceVerificationReport(
            producer_id=expected_producer_id,
            enrolled=False,
            status_code="PRODUCER_NOT_ENROLLED",
            can_execute=False,
            terminal_authority="V17_TERMINAL_REDUCER",
            verified_markets={},
            held_markets={},
            errors=[f"Enrollment manifest not found: {manifest_path}"],
        )

    manifest: dict[str, Any] = json.loads(manifest_path.read_text())

    # 1. Hard governance lock check
    if manifest.get("can_execute") is not False:
        errors.append("Manifest can_execute must be strictly false.")
    if manifest.get("terminal_authority") != "V17_TERMINAL_REDUCER":
        errors.append(f"Invalid terminal_authority: {manifest.get('terminal_authority')}")
    if manifest.get("producer_id") != expected_producer_id:
        errors.append(f"Unexpected producer_id: {manifest.get('producer_id')}")

    if errors:
        return EvidenceVerificationReport(
            producer_id=str(manifest.get("producer_id", expected_producer_id)),
            enrolled=False,
            status_code="GOVERNANCE_VIOLATION",
            can_execute=False,
            terminal_authority="V17_TERMINAL_REDUCER",
            verified_markets={},
            held_markets={},
            errors=errors,
        )

    # 2. Verify each sport's artifact SHA-256, governance flags, line mode, provenance, sources
    for sport, entry in manifest.get("sports", {}).items():
        art_path = Path(entry["artifact_path"])
        if not art_path.is_absolute():
            art_path = repo_root / art_path
        if not art_path.exists():
            errors.append(f"[{sport}] Missing artifact: {art_path}")
            continue

        actual_art_sha = _sha256(art_path)
        if actual_art_sha != entry.get("artifact_sha256"):
            errors.append(f"[{sport}] Artifact SHA-256 mismatch for {art_path.name}")
            continue

        art = json.loads(art_path.read_text())
        if art.get("can_execute") is not False or art.get("terminal_authority") != "V17_TERMINAL_REDUCER":
            errors.append(f"[{sport}] Artifact governance lock mismatch in {art_path.name}")
            continue

        markets = art.get("markets") if isinstance(art.get("markets"), dict) else {}
        # Cross-check manifest certified/held lists against actual gate_passed booleans
        art_passed = sorted(m for m, cfg in markets.items() if cfg.get("gate_passed"))
        art_held = sorted(m for m, cfg in markets.items() if not cfg.get("gate_passed"))
        if sorted(entry.get("certified_markets", [])) != art_passed:
            errors.append(f"[{sport}] Manifest certified_markets does not match artifact gate_passed list.")
            continue

        _validate_certified_line_modes(sport, markets, errors)

        # The feeder receipt is always read; verify_source_parquets=False skips only byte-hash checks.
        feeder_provenance = _verify_source_parquet_and_feeder_receipt(
            sport=sport,
            art=art,
            repo_root=repo_root,
            errors=errors,
            verify_hashes=verify_source_parquets,
        )
        _validate_source_provenance(
            sport, art, feeder_provenance, source_provenance_verifier, errors
        )

        # Only record markets when this sport had no new errors in this iteration.
        sport_error_prefix = f"[{sport}"
        if not any(e.startswith(sport_error_prefix) for e in errors):
            verified_markets[sport] = art_passed
            held_markets[sport] = art_held

    if errors:
        governance_markers = (
            "governance lock",
            "can_execute",
            "line_eval_mode",
            "source_provenance",
            "offer_attestation",
            "settlement_attestation",
            "source_rights",
            "timestamp_attestation",
            "pseudo/diagnostic",
        )
        status = (
            "GOVERNANCE_VIOLATION"
            if any(any(marker in e.lower() for marker in governance_markers) for e in errors)
            else "EVIDENCE_CHECKSUM_MISMATCH"
        )
        return EvidenceVerificationReport(
            producer_id=expected_producer_id,
            enrolled=False,
            status_code=status,
            can_execute=False,
            terminal_authority="V17_TERMINAL_REDUCER",
            verified_markets={},
            held_markets={},
            errors=errors,
        )

    return EvidenceVerificationReport(
        producer_id=expected_producer_id,
        enrolled=True,
        status_code="ENROLLED_VERIFIED",
        can_execute=False,
        terminal_authority="V17_TERMINAL_REDUCER",
        verified_markets=verified_markets,
        held_markets=held_markets,
        errors=[],
    )
