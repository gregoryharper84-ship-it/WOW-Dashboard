"""WOW-SI-20261130 SI-E: research-only source provenance / dedup helpers.

Source agreement is never model probability. Rights/settlement remain
external blockers (B08). No private Discord content is ingested here.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Iterable, Mapping

CAN_EXECUTE = False


@dataclass(frozen=True)
class SourceObservation:
    source_id: str
    share_id: str
    captured_at: str
    payload_digest: str
    rights_authorized: bool


@dataclass(frozen=True)
class ProvenanceLedger:
    unique_share_ids: tuple[str, ...]
    duplicate_share_ids: tuple[str, ...]
    unauthorized_sources: tuple[str, ...]
    unmatched_explicit: tuple[str, ...]
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "unique_share_ids": list(self.unique_share_ids),
            "duplicate_share_ids": list(self.duplicate_share_ids),
            "unauthorized_sources": list(self.unauthorized_sources),
            "unmatched_explicit": list(self.unmatched_explicit),
            "can_execute": False,
            "source_agreement_is_not_probability": True,
        }


def digest_payload(payload: Mapping[str, Any] | str | bytes) -> str:
    if isinstance(payload, bytes):
        raw = payload
    elif isinstance(payload, str):
        raw = payload.encode("utf-8")
    else:
        raw = repr(sorted(payload.items())).encode("utf-8")
    return sha256(raw).hexdigest()


def build_provenance_ledger(
    observations: Iterable[SourceObservation],
    *,
    unmatched_explicit: Iterable[str] = (),
) -> ProvenanceLedger:
    seen: dict[str, int] = {}
    unauthorized: list[str] = []
    for obs in observations:
        seen[obs.share_id] = seen.get(obs.share_id, 0) + 1
        if not obs.rights_authorized:
            unauthorized.append(obs.source_id)
    unique = tuple(sorted(k for k, n in seen.items() if n == 1))
    duplicates = tuple(sorted(k for k, n in seen.items() if n > 1))
    return ProvenanceLedger(
        unique_share_ids=unique,
        duplicate_share_ids=duplicates,
        unauthorized_sources=tuple(sorted(set(unauthorized))),
        unmatched_explicit=tuple(unmatched_explicit),
    )
