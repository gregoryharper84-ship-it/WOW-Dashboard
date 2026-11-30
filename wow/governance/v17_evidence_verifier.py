import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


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

    # 2. Verify each sport's artifact SHA-256, governance flags, and market gate parity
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

        # Cross-check manifest certified/held lists against actual gate_passed booleans
        art_passed = sorted(m for m, cfg in art["markets"].items() if cfg.get("gate_passed"))
        art_held = sorted(m for m, cfg in art["markets"].items() if not cfg.get("gate_passed"))
        if sorted(entry.get("certified_markets", [])) != art_passed:
            errors.append(f"[{sport}] Manifest certified_markets does not match artifact gate_passed list.")
            continue

        # Optional deep check against the underlying training Parquet file
        if verify_source_parquets:
            run_id = art["source_run_id"]
            pq_path = repo_root / "datasets" / "wow_training_ready" / f"wow_{sport}_train_{run_id}.parquet"
            if not pq_path.exists():
                errors.append(f"[{sport}] Source training Parquet missing: {pq_path}")
                continue
            if _sha256(pq_path) != art.get("source_parquet_sha256"):
                errors.append(f"[{sport}] Source Parquet SHA-256 mismatch: {pq_path.name}")
                continue

        verified_markets[sport] = art_passed
        held_markets[sport] = art_held

    if errors:
        status = (
            "GOVERNANCE_VIOLATION"
            if any("governance lock" in e.lower() for e in errors)
            else "EVIDENCE_CHECKSUM_MISMATCH"
        )
        return EvidenceVerificationReport(
            producer_id=expected_producer_id,
            enrolled=False,
            status_code=status,
            can_execute=False,
            terminal_authority="V17_TERMINAL_REDUCER",
            verified_markets=verified_markets,
            held_markets=held_markets,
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
