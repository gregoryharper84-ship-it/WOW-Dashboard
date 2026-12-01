import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


REQUIRED_LINE_EVAL_MODE = "real_closing_lines"
_TRAINING_READY_DIR = Path("datasets") / "wow_training_ready"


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


def _validate_source_provenance(sport: str, art: dict[str, Any], errors: list[str]) -> None:
    """Require authenticated offer/settlement/source-rights/timestamp provenance."""
    prov = art.get("source_provenance")
    if not isinstance(prov, dict):
        errors.append(
            f"[{sport}] Missing source_provenance (offer/settlement/source-rights/timestamp)."
        )
        return

    offer = prov.get("offer_attestation")
    if not isinstance(offer, dict) or offer.get("status") != "VERIFIED":
        errors.append(f"[{sport}] offer_attestation.status must be VERIFIED.")
    elif not _nonempty_str(offer.get("source_id")) or not _nonempty_str(offer.get("captured_at_utc")):
        errors.append(f"[{sport}] offer_attestation requires source_id and captured_at_utc.")

    settlement = prov.get("settlement_attestation")
    if not isinstance(settlement, dict) or settlement.get("status") != "VERIFIED":
        errors.append(f"[{sport}] settlement_attestation.status must be VERIFIED.")
    elif not _nonempty_str(settlement.get("source_id")) or not _nonempty_str(
        settlement.get("captured_at_utc")
    ):
        errors.append(f"[{sport}] settlement_attestation requires source_id and captured_at_utc.")

    rights = prov.get("source_rights")
    if not isinstance(rights, dict):
        errors.append(f"[{sport}] Missing source_rights provenance.")
    else:
        if rights.get("status") != "AUTHORIZED":
            errors.append(f"[{sport}] source_rights.status must be AUTHORIZED.")
        if rights.get("production_use_authorized") is not True:
            errors.append(f"[{sport}] source_rights.production_use_authorized must be true.")
        if not _nonempty_str(rights.get("receipt_id")):
            errors.append(f"[{sport}] source_rights.receipt_id is required.")

    ts = prov.get("timestamp_attestation")
    if not isinstance(ts, dict) or ts.get("status") != "VERIFIED":
        errors.append(f"[{sport}] timestamp_attestation.status must be VERIFIED.")
    elif not _nonempty_str(ts.get("as_of_utc")):
        errors.append(f"[{sport}] timestamp_attestation.as_of_utc is required.")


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
) -> None:
    run_id = art.get("source_run_id")
    if not _nonempty_str(run_id):
        errors.append(f"[{sport}] source_run_id missing; cannot verify training Parquet/receipt.")
        return

    train_dir = repo_root / _TRAINING_READY_DIR
    pq_path = train_dir / f"wow_{sport}_train_{run_id}.parquet"
    receipt_path = train_dir / f"feeder_receipt_{run_id}.json"

    if not pq_path.exists():
        errors.append(f"[{sport}] Source training Parquet missing: {pq_path}")
        return
    actual_pq_sha = _sha256(pq_path)
    declared_pq_sha = art.get("source_parquet_sha256")
    if actual_pq_sha != declared_pq_sha:
        errors.append(f"[{sport}] Source Parquet SHA-256 mismatch: {pq_path.name}")
        return

    if not receipt_path.exists():
        errors.append(f"[{sport}] Feeder receipt missing: {receipt_path}")
        return
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"[{sport}] Feeder receipt unreadable: {exc}")
        return

    outputs = receipt.get("outputs") if isinstance(receipt, dict) else None
    sport_out = outputs.get(sport) if isinstance(outputs, dict) else None
    receipt_sha = sport_out.get("sha256") if isinstance(sport_out, dict) else None
    if receipt_sha != actual_pq_sha or receipt_sha != declared_pq_sha:
        errors.append(
            f"[{sport}] Feeder receipt SHA-256 does not match artifact/source Parquet "
            f"(receipt={receipt_sha!r}, artifact={declared_pq_sha!r}, file={actual_pq_sha!r})."
        )


def verify_v17_producer_enrollment(
    manifest_path: Path,
    repo_root: Path,
    expected_producer_id: str = "wow_offline_calibrator_v3",
    verify_source_parquets: bool = True,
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
        _validate_source_provenance(sport, art, errors)

        # Fail closed: source Parquet + feeder-receipt hash verification is required by default.
        # Callers may pass verify_source_parquets=False only for isolated unit tests.
        if verify_source_parquets:
            _verify_source_parquet_and_feeder_receipt(
                sport=sport,
                art=art,
                repo_root=repo_root,
                errors=errors,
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
