"""WOW-SI-20261130 external blocker status (B02–B08).

Evidence-only evaluator. Never authorizes production use, invents Parquets,
flips Open Matchday rights, or clears enrollment. Callers inject already-read
evidence; this module does not reach network or mutate ledgers.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

B02 = "B02_WRITER_ADMISSION"
B03 = "B03_NBA_PLAYER_EVIDENCE"
B04 = "B04_NBA_CERTIFICATION"
B05 = "B05_SPECIALIZED_MARKETS"
B06 = "B06_SOCCER_PASSES_RIGHTS"
B07 = "B07_NFL_Q1_COMBINED_KICKER"
B08 = "B08_SOURCE_RIGHTS_SETTLEMENT"


@dataclass(frozen=True)
class ExternalBlockerStatus:
    blocker_id: str
    disposition: str  # EXTERNAL_HOLD | CODE_PROBE_READY | CLOSED
    reason_code: str
    enrollment_permitted: bool
    can_execute: bool = False
    terminal_authority: str = TERMINAL_AUTHORITY

    def as_dict(self) -> dict[str, Any]:
        return {
            "blocker_id": self.blocker_id,
            "disposition": self.disposition,
            "reason_code": self.reason_code,
            "enrollment_permitted": False,
            "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }


def evaluate_b02_admission(
    *,
    provider_route: Mapping[str, Any] | None,
    openai_key_present: bool,
) -> ExternalBlockerStatus:
    """Classify engineering writer admission from a dispatcher route receipt."""
    route = provider_route or {}
    reason = str(route.get("reason") or "")
    action = str(route.get("action") or "")
    provider = str(route.get("provider") or "")

    if (
        action == "DISPATCH"
        and provider == "openai"
        and "CREDENTIAL_RESTORED_PRIMARY_PROBE" in reason
    ):
        return ExternalBlockerStatus(
            blocker_id=B02,
            disposition="CODE_PROBE_READY",
            reason_code="CREDENTIAL_RESTORED_PRIMARY_PROBE",
            enrollment_permitted=False,
        )
    if action == "DISPATCH" and provider in {"openai", "anthropic"}:
        return ExternalBlockerStatus(
            blocker_id=B02,
            disposition="CLOSED",
            reason_code="PROVIDER_ADMITTED",
            enrollment_permitted=False,
        )
    if "OPENAI_API_KEY_MISSING" in reason and not openai_key_present:
        return ExternalBlockerStatus(
            blocker_id=B02,
            disposition="EXTERNAL_HOLD",
            reason_code="OPENAI_API_KEY_MISSING",
            enrollment_permitted=False,
        )
    if "SECONDARY_UNAVAILABLE_OR_FAILED" in reason and not openai_key_present:
        return ExternalBlockerStatus(
            blocker_id=B02,
            disposition="EXTERNAL_HOLD",
            reason_code="NO_HEALTHY_ENGINEERING_PROVIDER",
            enrollment_permitted=False,
        )
    return ExternalBlockerStatus(
        blocker_id=B02,
        disposition="EXTERNAL_HOLD",
        reason_code="ADMISSION_UNPROVEN",
        enrollment_permitted=False,
    )


def evaluate_b03_nba_evidence(
    *,
    nba_prop_rows: int,
    source_parquet_present: bool,
) -> ExternalBlockerStatus:
    if nba_prop_rows > 0 and source_parquet_present:
        return ExternalBlockerStatus(
            blocker_id=B03,
            disposition="CLOSED",
            reason_code="NBA_PLAYER_EVIDENCE_PRESENT",
            enrollment_permitted=False,
        )
    reason = "NBA_SOURCE_PARQUET_ABSENT" if not source_parquet_present else "NBA_PROP_EVIDENCE_ABSENT"
    return ExternalBlockerStatus(
        blocker_id=B03,
        disposition="EXTERNAL_HOLD",
        reason_code=reason,
        enrollment_permitted=False,
    )


def evaluate_b06_open_matchday(
    *,
    review_status: str | None,
    production_use_authorized: bool,
    unresolved_upstream_rights: bool,
) -> ExternalBlockerStatus:
    if (
        production_use_authorized
        and not unresolved_upstream_rights
        and review_status == "APPROVED"
    ):
        return ExternalBlockerStatus(
            blocker_id=B06,
            disposition="CLOSED",
            reason_code="OPEN_MATCHDAY_RIGHTS_APPROVED",
            enrollment_permitted=False,
        )
    if review_status == "PENDING_INDEPENDENT_REVIEW" or unresolved_upstream_rights:
        return ExternalBlockerStatus(
            blocker_id=B06,
            disposition="EXTERNAL_HOLD",
            reason_code="OPEN_MATCHDAY_PENDING_INDEPENDENT_REVIEW",
            enrollment_permitted=False,
        )
    return ExternalBlockerStatus(
        blocker_id=B06,
        disposition="EXTERNAL_HOLD",
        reason_code="OPEN_MATCHDAY_RIGHTS_UNRESOLVED",
        enrollment_permitted=False,
    )


def evaluate_b08_capture_attestations(*, attestation_count: int) -> ExternalBlockerStatus:
    if attestation_count > 0:
        return ExternalBlockerStatus(
            blocker_id=B08,
            disposition="CLOSED",
            reason_code="CAPTURE_ATTESTATIONS_PRESENT",
            enrollment_permitted=False,
        )
    return ExternalBlockerStatus(
        blocker_id=B08,
        disposition="EXTERNAL_HOLD",
        reason_code="CAPTURE_ATTESTATIONS_ABSENT",
        enrollment_permitted=False,
    )


def evaluate_si_external_blockers(
    *,
    provider_route: Mapping[str, Any] | None,
    openai_key_present: bool,
    nba_prop_rows: int,
    source_parquet_present: bool,
    open_matchday_rights: Mapping[str, Any] | None,
    attestation_count: int,
    niche_build_required: bool = True,
    nfl_q1_kicker_built: bool = False,
    nba_certification_complete: bool = False,
) -> dict[str, Any]:
    """Aggregate B02–B08. Enrollment stays false until authentic capture/rights exist."""
    rights = open_matchday_rights or {}
    statuses = [
        evaluate_b02_admission(
            provider_route=provider_route,
            openai_key_present=openai_key_present,
        ),
        evaluate_b03_nba_evidence(
            nba_prop_rows=nba_prop_rows,
            source_parquet_present=source_parquet_present,
        ),
        ExternalBlockerStatus(
            blocker_id=B04,
            disposition="CLOSED" if nba_certification_complete else "EXTERNAL_HOLD",
            reason_code=(
                "NBA_CERTIFICATION_COMPLETE"
                if nba_certification_complete
                else "NBA_CERTIFICATION_DEPENDS_ON_B03"
            ),
            enrollment_permitted=False,
        ),
        ExternalBlockerStatus(
            blocker_id=B05,
            disposition="EXTERNAL_HOLD" if niche_build_required else "CLOSED",
            reason_code=(
                "SPECIALIZED_MARKETS_BUILD_REQUIRED"
                if niche_build_required
                else "SPECIALIZED_MARKETS_BUILT"
            ),
            enrollment_permitted=False,
        ),
        evaluate_b06_open_matchday(
            review_status=rights.get("review_status"),
            production_use_authorized=bool(rights.get("production_use_authorized")),
            unresolved_upstream_rights=bool(rights.get("unresolved_upstream_rights")),
        ),
        ExternalBlockerStatus(
            blocker_id=B07,
            disposition="CLOSED" if nfl_q1_kicker_built else "EXTERNAL_HOLD",
            reason_code=(
                "NFL_Q1_COMBINED_KICKER_BUILT"
                if nfl_q1_kicker_built
                else "NFL_Q1_COMBINED_KICKER_UNBUILT"
            ),
            enrollment_permitted=False,
        ),
        evaluate_b08_capture_attestations(attestation_count=attestation_count),
    ]
    external_hold_ids = [
        s.blocker_id for s in statuses if s.disposition == "EXTERNAL_HOLD"
    ]
    # Enrollment stays HOLD until authentic capture and rights exist; this
    # evaluator never promotes enrollment from injected evidence alone.
    return {
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "enrollment_hold": True,
        "enrollment_permitted": False,
        "blockers": [s.as_dict() for s in statuses],
        "external_hold_ids": external_hold_ids,
    }
