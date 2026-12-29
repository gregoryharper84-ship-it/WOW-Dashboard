"""Training-corpus integrity audit (WOW-V17-ARCH-001-J chunk 2).

Read-only analysis of already-stored training records. It never deletes,
rewrites or mutates a record: it only reports, and it assigns partitions
in memory so a caller can train without a duplicate event crossing a split.

Covers: duplicate events across partitions, source-version history (repeated
representations with different manifest hashes are kept as versions, not
dropped), replay binding to an immutable manifest hash, conflicting
features/outcomes/event times, reconstructed-vs-archived provenance,
missing / constant / default-filled features, and post-event leakage.

can_execute is always false.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from typing import Any, Iterable, Mapping, Sequence

INTEGRITY_VERSION = "V17_TRAINING_CORPUS_INTEGRITY_V1"
ARCHIVED_PREGAME = "ARCHIVED_PREGAME"
RECONSTRUCTED = "RECONSTRUCTED_HISTORICAL"
PROVENANCE_CLASSES = (ARCHIVED_PREGAME, RECONSTRUCTED)
_SHA = re.compile(r"^[0-9a-f]{64}$")
_INERT = {"can_execute": False, "mutates_production_data": False, "deletes_records": False}


def _ts(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


def group_events(records: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], list[Mapping[str, Any]]]:
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in records:
        groups[(str(r.get("model_family") or ""), str(r.get("event_id") or ""))].append(r)
    return groups


def find_conflicts(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Representations of one (family, event) that disagree on features, outcome or event time."""
    out: list[dict[str, Any]] = []
    for (family, event_id), reps in group_events(records).items():
        if len(reps) < 2:
            continue
        for field in ("features", "outcome", "event_time"):
            if len({_canon(r.get(field)) for r in reps}) > 1:
                out.append({"model_family": family, "event_id": event_id, "field": field,
                            "code": f"CONFLICTING_{field.upper()}"})
    return out


def source_version_history(records: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], list[str]]:
    """Every distinct manifest hash seen for an event is preserved, oldest stored first."""
    hist: dict[tuple[str, str], list[str]] = {}
    for key, reps in group_events(records).items():
        seen: list[str] = []
        for r in sorted(reps, key=lambda r: str(r.get("stored_at") or "")):
            m = str(r.get("source_manifest_sha256") or "")
            if m and m not in seen:
                seen.append(m)
        hist[key] = seen
    return hist


def assign_partitions(
    records: Sequence[Mapping[str, Any]], boundaries: Mapping[str, str]
) -> dict[str, str]:
    """Chronological partition per *event*, so every representation shares one.

    ``boundaries``: ``train_end`` < ``calibration_end``; later events go to evaluation.
    Raises if an event's representations disagree on event time (conflict).
    """
    train_end, cal_end = _ts(boundaries.get("train_end")), _ts(boundaries.get("calibration_end"))
    if train_end is None or cal_end is None or not train_end < cal_end:
        raise ValueError("boundaries need timezone-aware train_end < calibration_end")
    assigned: dict[str, str] = {}
    for (family, event_id), reps in group_events(records).items():
        times = {_canon(r.get("event_time")) for r in reps}
        if len(times) != 1:
            raise ValueError(f"CONFLICTING_EVENT_TIME:{family}:{event_id}")
        t = _ts(reps[0].get("event_time"))
        if t is None:
            raise ValueError(f"EVENT_TIME_INVALID:{family}:{event_id}")
        assigned[f"{family}:{event_id}"] = "train" if t <= train_end else "calibration" if t <= cal_end else "evaluation"
    return assigned


def partition_leakage(records: Sequence[Mapping[str, Any]], partitions: Mapping[str, Mapping[str, str]]) -> list[dict[str, str]]:
    """``partitions``: representation key -> {family, event_id, partition}; flags events in >1 partition."""
    seen: dict[tuple[str, str], set[str]] = defaultdict(set)
    for info in partitions.values():
        seen[(info["model_family"], info["event_id"])].add(info["partition"])
    return [{"model_family": f, "event_id": e, "code": "DUPLICATE_EVENT_CROSSES_PARTITIONS"}
            for (f, e), parts in seen.items() if len(parts) > 1]


def check_replay_binding(replay: Mapping[str, Any], manifest_registry: Mapping[str, str]) -> list[str]:
    """Replay must name a manifest hash and match the immutable registered one exactly."""
    problems: list[str] = []
    mid, claimed = str(replay.get("manifest_id") or ""), str(replay.get("source_manifest_sha256") or "")
    if not _SHA.match(claimed):
        problems.append("REPLAY_MANIFEST_HASH_MISSING_OR_INVALID")
    registered = manifest_registry.get(mid)
    if registered is None:
        problems.append("REPLAY_MANIFEST_NOT_REGISTERED")
    elif claimed != registered:
        problems.append("SOURCE_CHECKSUM_MISMATCH")
    return problems


def check_provenance(record: Mapping[str, Any]) -> list[str]:
    cls = record.get("provenance_class")
    if cls not in PROVENANCE_CLASSES:
        return ["PROVENANCE_CLASS_MISSING"]
    if cls == ARCHIVED_PREGAME and not record.get("archived_at"):
        return ["ARCHIVED_PREGAME_WITHOUT_ARCHIVE_TIMESTAMP"]
    if cls == ARCHIVED_PREGAME:
        a, e = _ts(record.get("archived_at")), _ts(record.get("event_time"))
        if a is None or e is None or a >= e:
            return ["ARCHIVED_PREGAME_NOT_BEFORE_EVENT"]
    return []


def fitted_eligibility(record: Mapping[str, Any]) -> bool:
    """Only archived pregame evidence counts as authentic pregame evidence."""
    return record.get("provenance_class") == ARCHIVED_PREGAME and not check_provenance(record)


def feature_quality(
    records: Sequence[Mapping[str, Any]], *, defaults: Mapping[str, Any] | None = None,
    default_fill_threshold: float = 0.5,
) -> dict[str, dict[str, Any]]:
    """Per feature: missing, constant, or default-filled (share of rows equal to its default)."""
    defaults = defaults or {}
    names = sorted({k for r in records for k in (r.get("features") or {})})
    n = len(records)
    out: dict[str, dict[str, Any]] = {}
    for name in names:
        vals = [(r.get("features") or {}).get(name) for r in records]
        present = [v for v in vals if v is not None]
        flags: list[str] = []
        if n and len(present) < n:
            flags.append("MISSING")
        if len(present) == 0:
            flags.append("UNAVAILABLE")
        elif len({_canon(v) for v in present}) == 1:
            flags.append("CONSTANT")
        if name in defaults and present:
            share = sum(1 for v in present if v == defaults[name]) / len(present)
            if share >= default_fill_threshold:
                flags.append("DEFAULT_FILLED")
        out[name] = {"flags": flags, "missing_n": n - len(present)}
    return out


def post_event_leakage(records: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """A feature observed at or after event time cannot be a pregame feature."""
    bad = []
    for r in records:
        event = _ts(r.get("event_time"))
        asof = r.get("feature_as_of") or {}
        for name, when in asof.items():
            t = _ts(when)
            if event is None or t is None or t >= event:
                bad.append({"event_id": str(r.get("event_id")), "feature": name, "code": "POST_EVENT_FEATURE"})
    return bad


def audit_corpus(
    records: Sequence[Mapping[str, Any]], *, boundaries: Mapping[str, str] | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    conflicts = find_conflicts(records)
    leaks = post_event_leakage(records)
    prov = [{"event_id": str(r.get("event_id")), "code": c} for r in records for c in check_provenance(r)]
    groups = group_events(records)
    result: dict[str, Any] = {
        "integrity_version": INTEGRITY_VERSION,
        "records": len(records),
        "events": len(groups),
        "duplicate_representation_events": sum(1 for g in groups.values() if len(g) > 1),
        "conflicts": conflicts,
        "post_event_leakage": leaks,
        "provenance_problems": prov,
        "multi_manifest_events": sum(1 for v in source_version_history(records).values() if len(v) > 1),
        "feature_quality": feature_quality(records, defaults=defaults),
        "fit_ready": not (conflicts or leaks or prov),
        **_INERT,
    }
    if boundaries:
        try:
            result["partitions"] = assign_partitions(records, boundaries)
        except ValueError as exc:
            result["fit_ready"] = False
            result["partition_error"] = str(exc)
    return result


def corpus_digest(records: Sequence[Mapping[str, Any]]) -> str:
    """Order-independent digest to bind a replay to the exact records audited."""
    lines = sorted(_canon(r) for r in records)
    return sha256("\n".join(lines).encode("utf-8")).hexdigest()
