"""Shared prospective forward-evidence lifecycle for research candidates.

One mechanism for every sport that refits research candidates but never
captured them before the event (NCAAF first; NHL, NCAAB, soccer adapters):

1. Freeze: the first eligible candidate becomes the EVALUATION registration
   for its sport/league/market. Later refits never move it, so the
   certification cohort stays on one exact artifact. A challenger needs its
   own registration row.
2. Capture: score upcoming events with the frozen artifact and insert an
   immutable pregame row. The database sets created_at from its own clock
   and rejects rows at or after kickoff, rows for another artifact, and
   probability vectors that are not normalized inside (0, 1).
3. Settle: record official outcomes for captured events after kickoff.
4. Grade: ``wow_v17_forward_evidence_graded`` joins the latest pregame
   capture to its settlement; the receipt carries a scorecard.

Evidence only. Nothing here certifies, promotes, publishes, ranks or
executes, and no terminal label reads these tables. One event's failure is
counted by code and never stops the others; a sport's failure is returned in
its receipt and never raises into maintenance. can_execute is always false.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

CAN_EXECUTE = False
REGISTRATION_TABLE = "wow_v17_forward_evidence_registrations"
CAPTURE_TABLE = "wow_v17_forward_evidence_captures"
SETTLEMENT_TABLE = "wow_v17_forward_evidence_settlements"
GRADED_VIEW = "wow_v17_forward_evidence_graded"
BOUND_CALIBRATOR_TABLE = "wow_v17_forward_bound_calibrators"
CANDIDATE_TABLE = "wow_d1_candidate_artifacts"
FREEZE_POLICY = "FIRST_ELIGIBLE_CANDIDATE_FROZEN_V1"
OUTCOME_KEYS = {
    "BINARY_HOME_AWAY": ("AWAY", "HOME"),
    "THREE_WAY_1X2": ("AWAY", "DRAW", "HOME"),
}
DEFAULT_HORIZON_DAYS = 8
SETTLEMENT_GRACE = timedelta(hours=3)
SETTLEMENT_LOOKBACK = timedelta(days=21)
MAX_EVENTS_PER_RUN = 400
READ_PAGE = 1000
EVENT_ID_BATCH = 200
SETTLEMENT_BATCH = 100
_INERT = {
    "probability_publishable": False,
    "rank_eligible": False,
    "automatic_certification": False,
    "automatic_promotion": False,
    "can_execute": False,
}


class ForwardEvidenceBlocked(RuntimeError):
    """A typed, expected stop. ``code`` is safe to log and report."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class EventIdentity:
    official_event_id: str
    event_start_time_utc: datetime
    home_participant: str
    away_participant: str
    identity_provider: str
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Forecast:
    probabilities: Mapping[str, float]
    features: Mapping[str, Any]
    source_history_digest: str


class SportAdapter(Protocol):
    sport: str
    league: str
    market_family: str
    model_family: str
    outcome_space: str

    def eligible_candidates(self, db: Any, now: datetime) -> Sequence[Mapping[str, Any]]: ...
    def verify_candidate(self, candidate: Mapping[str, Any], now: datetime) -> None: ...
    def upcoming_events(self, db: Any, now: datetime, horizon: timedelta) -> Sequence[EventIdentity]: ...
    def load_context(self, db: Any, now: datetime) -> Any: ...
    def score(self, event: EventIdentity, context: Any, candidate: Mapping[str, Any], now: datetime) -> Forecast: ...
    def settlements(self, db: Any, pending: Sequence[Mapping[str, Any]]) -> Sequence[Mapping[str, Any]]: ...


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _aware(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_TIME_NOT_TIMEZONE_AWARE")
    return parsed.astimezone(timezone.utc)


def _rows(response: Any) -> list[Mapping[str, Any]]:
    data = getattr(response, "data", None)
    if not isinstance(data, list) or not all(isinstance(row, Mapping) for row in data):
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_READ_INVALID")
    return data


def _read_all(query_fn: Any, key: str = "capture_id") -> list[Mapping[str, Any]]:
    """Read every row of a filtered query by advancing a unique key.

    PostgREST caps each response (1,000 rows in production) whatever ``limit``
    asks for, and says nothing when it does. Only an empty page ends the read,
    so a lower cap cannot hide rows. ``query_fn`` returns a fresh query that
    selects ``key``.
    """
    rows: list[Mapping[str, Any]] = []
    cursor: str | None = None
    while True:
        query = query_fn()
        if cursor is not None:
            query = query.gt(key, cursor)
        batch = _rows(query.order(key).limit(READ_PAGE).execute())
        if not batch:
            return rows
        for row in batch:
            value = row.get(key)
            if value is None or (cursor is not None and str(value) <= cursor):
                raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_PAGE_CURSOR_INVALID")
            cursor = str(value)
        rows.extend(batch)


def _code(exc: BaseException, default: str) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.strip() and len(code) <= 120:
        code = code.strip()
        # A bare SQLSTATE (for example 42P01 before the migration exists).
        if len(code) == 5 and code.isalnum() and code.upper() == code:
            return f"FORWARD_EVIDENCE_DB_{code}"
        return code
    return default


def _is_duplicate(exc: BaseException) -> bool:
    text = f"{getattr(exc, 'code', '')} {exc}"
    return "23505" in text or "duplicate key" in text.lower()


def validate_probabilities(outcome_space: str, probabilities: Mapping[str, Any]) -> dict[str, float]:
    """Mirror of the database capture guard; reject before any write."""
    keys = OUTCOME_KEYS.get(outcome_space)
    if keys is None:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_OUTCOME_SPACE_INVALID")
    if not isinstance(probabilities, Mapping) or tuple(sorted(probabilities)) != keys:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_PROBABILITY_KEYS_INVALID")
    values: dict[str, float] = {}
    for key in keys:
        raw = probabilities[key]
        if type(raw) not in (int, float) or not math.isfinite(float(raw)) or not 0 < float(raw) < 1:
            raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_PROBABILITY_DOMAIN_INVALID")
        values[key] = float(raw)
    if abs(sum(values.values()) - 1.0) > 1e-6:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_PROBABILITIES_NOT_NORMALIZED")
    return values


def _challenger_registration(db: Any, adapter: Any) -> Mapping[str, Any]:
    """The one pre-registered CHALLENGER row the adapter pins. Never created here."""
    rows = _rows(
        db.table(REGISTRATION_TABLE).select("*")
        .eq("registration_id", adapter.registration_id).limit(2).execute()
    )
    if not rows:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_CHALLENGER_NOT_REGISTERED")
    row = rows[0]
    if len(rows) != 1 or row.get("cohort_role") != "CHALLENGER" or any(
            row.get(key) != getattr(adapter, key)
            for key in ("sport", "league", "market_family", "model_family", "outcome_space")):
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_CHALLENGER_REGISTRATION_MISMATCH")
    return row


def ensure_registration(db: Any, adapter: SportAdapter, now: datetime) -> Mapping[str, Any]:
    """Return the frozen EVALUATION registration, creating it once.

    An adapter whose ``cohort_role`` is CHALLENGER reads its own pinned
    registration instead and can never create or alter an EVALUATION row.
    """
    if getattr(adapter, "cohort_role", "EVALUATION") == "CHALLENGER":
        return _challenger_registration(db, adapter)

    def read() -> list[Mapping[str, Any]]:
        return _rows(
            db.table(REGISTRATION_TABLE).select("*")
            .eq("sport", adapter.sport).eq("league", adapter.league)
            .eq("market_family", adapter.market_family).eq("cohort_role", "EVALUATION")
            .limit(2).execute()
        )

    existing = read()
    if len(existing) > 1:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_REGISTRATION_AMBIGUOUS")
    if existing:
        row = existing[0]
        if row.get("model_family") != adapter.model_family or row.get("outcome_space") != adapter.outcome_space:
            raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_REGISTRATION_FAMILY_MISMATCH")
        return row

    chosen = None
    for candidate in adapter.eligible_candidates(db, now):
        try:
            adapter.verify_candidate(candidate, now)
        except Exception:  # noqa: BLE001 - an invalid candidate is skipped, never frozen
            continue
        chosen = candidate
        break
    if chosen is None:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_NO_ELIGIBLE_CANDIDATE")
    row = {
        "sport": adapter.sport,
        "league": adapter.league,
        "market_family": adapter.market_family,
        "cohort_role": "EVALUATION",
        "outcome_space": adapter.outcome_space,
        "model_family": adapter.model_family,
        "candidate_table": CANDIDATE_TABLE,
        "candidate_id": str(chosen.get("candidate_id")),
        "model_artifact_version": str(chosen.get("model_artifact_version")),
        "artifact_checksum": str(chosen.get("artifact_checksum")),
        "training_dataset_hash": chosen.get("training_dataset_hash"),
        "freeze_policy": FREEZE_POLICY,
        "probability_publishable": False,
        "can_execute": False,
    }
    try:
        db.table(REGISTRATION_TABLE).insert(row).execute()
    except Exception as exc:  # noqa: BLE001
        if not _is_duplicate(exc):  # a concurrent run froze first; re-read below
            raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_REGISTRATION_WRITE_FAILED") from exc
    existing = read()
    if len(existing) != 1:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_REGISTRATION_READBACK_FAILED")
    return existing[0]


def load_frozen_candidate(db: Any, registration: Mapping[str, Any]) -> Mapping[str, Any]:
    rows = _rows(
        db.table(CANDIDATE_TABLE).select("*")
        .eq("candidate_id", registration["candidate_id"]).limit(2).execute()
    )
    if len(rows) != 1:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_FROZEN_CANDIDATE_NOT_FOUND")
    candidate = rows[0]
    if (candidate.get("artifact_checksum") != registration.get("artifact_checksum")
            or candidate.get("model_artifact_version") != registration.get("model_artifact_version")):
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_FROZEN_CANDIDATE_IDENTITY_MISMATCH")
    return candidate


def bound_bins_sha256(bins: Sequence[Mapping[str, Any]]) -> str:
    """Digest of a lower-bound calibrator's bins (the reviewed, frozen identity)."""
    keys = ("bin_index", "raw_min", "raw_max", "raw_mean", "n", "wins", "wilson_lower", "wilson_upper")
    canonical = [{key: row[key] for key in keys} for row in bins]
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def resolve_bound_calibrator(db: Any, adapter: Any, registration: Mapping[str, Any]) -> dict[str, Any]:
    """Bind the adapter's frozen lower-bound calibrator, or say exactly why not.

    ACTIVE only when the registered row belongs to this registration's frozen
    artifact and its bins hash to the reviewed digest pinned on the adapter.
    Any other status captures without a bound, so the gate stays fail-closed.
    """
    bound_id = getattr(adapter, "bound_calibrator_id", None)
    if not bound_id:
        return {"status": "NOT_CONFIGURED"}
    out = {"bound_calibrator_id": bound_id}
    try:
        rows = _rows(
            db.table(BOUND_CALIBRATOR_TABLE).select("bound_calibrator_id,registration_id,artifact_checksum,bins")
            .eq("bound_calibrator_id", bound_id).limit(2).execute()
        )
    except Exception as exc:  # noqa: BLE001 - typed status, never raises
        missing = str(getattr(exc, "code", "") or "") in ("42P01", "PGRST205")
        return {**out, "status": "FORWARD_BOUND_CALIBRATOR_SCHEMA_NOT_APPLIED" if missing
                else "FORWARD_BOUND_CALIBRATOR_READ_FAILED"}
    if len(rows) != 1:
        return {**out, "status": "FORWARD_BOUND_CALIBRATOR_NOT_REGISTERED"}
    row = rows[0]
    if (str(row.get("registration_id")) != str(registration.get("registration_id"))
            or row.get("artifact_checksum") != registration.get("artifact_checksum")):
        return {**out, "status": "FORWARD_BOUND_CALIBRATOR_REGISTRATION_MISMATCH"}
    try:
        digest = bound_bins_sha256(row["bins"])
    except (KeyError, TypeError):
        digest = None
    if digest is None or digest != getattr(adapter, "bound_calibrator_sha256", None):
        return {**out, "status": "FORWARD_BOUND_CALIBRATOR_DIGEST_MISMATCH"}
    # "_bins" is the verified, reviewed bin set; the run pops it before the
    # receipt is written so receipts stay small.
    return {**out, "status": "ACTIVE", "bins_sha256": digest, "_bins": list(row["bins"])}


# Owner decision 2026-12-08 19:58 UTC (Greg, #433): a sport may count its
# frozen candidate's untouched chronological test block toward the forward gate
# minimum, as a separately labelled replay group scored with the frozen lower
# bound. The model and the bound never saw these games, but they were not
# captured before kick-off and they are the games the registration was judged
# on, so they stay labelled; the live check still uses captured games only.
HOLDOUT_REPLAY_DECISION = "GREG_2026_12_08_1958_UTC_HOLDOUT_REPLAY"
NHL_HOLDOUT_REPLAY_ID = "NHL_HOLDOUT_REPLAY_V1"
NHL_HOLDOUT_REPLAY_DECISION = "OWNER_2026_12_08_NHL_HOLDOUT_CONDITIONAL_PROVENANCE"
HOLDOUT_REPLAY_DIR = Path(__file__).resolve().parents[1] / "data" / "forward_holdout_replays"


def holdout_rows_sha256(rows: Sequence[Mapping[str, Any]]) -> str:
    """Digest of a frozen holdout replay's rows (the reviewed identity)."""
    canonical = [{"official_event_id": str(row["official_event_id"]),
                  "event_start_time_utc": str(row["event_start_time_utc"]),
                  "probabilities": {"HOME": float(row["probabilities"]["HOME"]),
                                    "AWAY": float(row["probabilities"]["AWAY"])},
                  "outcome": str(row["outcome"])} for row in rows]
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_holdout_replay(replay_id: str) -> dict[str, Any]:
    """Load and validate a frozen holdout replay; raise a typed code on any defect."""
    try:
        document = json.loads((HOLDOUT_REPLAY_DIR / f"{replay_id.lower()}.json").read_text())
    except (OSError, ValueError) as exc:
        raise ForwardEvidenceBlocked("FORWARD_HOLDOUT_REPLAY_UNAVAILABLE") from exc
    rows = document.get("rows")
    if (document.get("holdout_replay_id") != replay_id or not isinstance(rows, list) or not rows
            or document.get("can_execute") is not False or document.get("probability_publishable") is not False):
        raise ForwardEvidenceBlocked("FORWARD_HOLDOUT_REPLAY_SCHEMA_INVALID")
    try:
        ids = [str(row["official_event_id"]) for row in rows]
        for row in rows:
            home, away = float(row["probabilities"]["HOME"]), float(row["probabilities"]["AWAY"])
            if not (0.0 < home < 1.0 and 0.0 < away < 1.0 and abs(home + away - 1.0) <= 1e-9
                    and row["outcome"] in ("HOME", "AWAY")):
                raise ForwardEvidenceBlocked("FORWARD_HOLDOUT_REPLAY_ROW_INVALID")
        digest = holdout_rows_sha256(rows)
    except (KeyError, TypeError, ValueError) as exc:
        raise ForwardEvidenceBlocked("FORWARD_HOLDOUT_REPLAY_ROW_INVALID") from exc
    if len(set(ids)) != len(ids) or len(rows) != int((document.get("block") or {}).get("n", -1)):
        raise ForwardEvidenceBlocked("FORWARD_HOLDOUT_REPLAY_ROW_INVALID")
    if digest != document.get("rows_sha256"):
        raise ForwardEvidenceBlocked("FORWARD_HOLDOUT_REPLAY_DIGEST_MISMATCH")
    return document


def resolve_holdout_replay(adapter: Any, registration: Mapping[str, Any]) -> dict[str, Any]:
    """Bind the adapter's frozen holdout replay, or say exactly why not (never raises)."""
    replay_id = getattr(adapter, "holdout_replay_id", None)
    if not replay_id:
        return {"status": "NOT_CONFIGURED"}
    out: dict[str, Any] = {"holdout_replay_id": replay_id}
    try:
        document = load_holdout_replay(replay_id)
    except ForwardEvidenceBlocked as exc:
        return {**out, "status": exc.code}
    if document["rows_sha256"] != getattr(adapter, "holdout_replay_sha256", None):
        return {**out, "status": "FORWARD_HOLDOUT_REPLAY_DIGEST_MISMATCH"}
    binding = document.get("binding") or {}
    if (str(binding.get("registration_id")) != str(registration.get("registration_id"))
            or binding.get("artifact_checksum") != registration.get("artifact_checksum")):
        return {**out, "status": "FORWARD_HOLDOUT_REPLAY_REGISTRATION_MISMATCH"}
    if replay_id == NHL_HOLDOUT_REPLAY_ID:
        block = document.get("block") or {}
        original_hash = registration.get("training_dataset_hash")
        if (not isinstance(block, Mapping) or not original_hash
                or any(binding.get(key) != registration.get(key) for key in (
                    "sport", "league", "market_family", "cohort_role", "candidate_id", "model_artifact_version"))
                or registration.get("sport") != "NHL"
                or document.get("owner_decision") != NHL_HOLDOUT_REPLAY_DECISION
                or block.get("name") != "CANDIDATE_CHRONOLOGICAL_UNTOUCHED_TEST_BLOCK"
                or block.get("fit_dataset_hash") != original_hash
                or block.get("registered_training_dataset_hash") != original_hash
                or (block.get("index_start"), block.get("index_end_exclusive"), block.get("n")) != (4902, 6128, 1226)
                or any(block.get(flag) is not False for flag in (
                    "model_fit_used_block", "bound_fit_used_block", "captured_before_kickoff"))):
            return {**out, "status": "NHL_HOLDOUT_REPLAY_PROVENANCE_MISMATCH"}
    return {**out, "status": "ACTIVE", "rows_sha256": document["rows_sha256"], "n": len(document["rows"]),
            "_rows": list(document["rows"])}


def bound_lower_bound(probabilities: Mapping[str, Any], bins: Sequence[Mapping[str, Any]]) -> tuple[str, float]:
    """(selected outcome, lower bound) exactly as the capture guard derives it.

    Selected side: the higher-probability team, ties HOME. Bin: nearest
    ``raw_mean`` to the selected probability, ties to the lowest bin index.
    """
    home, away = float(probabilities["HOME"]), float(probabilities["AWAY"])
    if not (0.0 < home < 1.0 and 0.0 < away < 1.0) or not bins:
        raise ForwardEvidenceBlocked("FORWARD_BOUND_INPUT_INVALID")
    side, p = ("HOME", home) if home >= away else ("AWAY", away)
    best = min(bins, key=lambda row: (abs(float(row["raw_mean"]) - p), int(row["bin_index"])))
    lower = float(best["wilson_lower"])
    if not 0.0 < lower < 1.0:
        raise ForwardEvidenceBlocked("FORWARD_BOUND_LOWER_DOMAIN_INVALID")
    return side, lower


def capture_row(registration: Mapping[str, Any], candidate: Mapping[str, Any], event: EventIdentity,
                forecast: Forecast, outcome_space: str, *,
                bound_calibrator_id: str | None = None) -> dict[str, Any]:
    # The row carries the identity of the artifact that actually scored; the
    # database guard rejects it unless that equals the frozen registration.
    if (candidate.get("artifact_checksum") != registration.get("artifact_checksum")
            or candidate.get("model_artifact_version") != registration.get("model_artifact_version")):
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_FROZEN_CANDIDATE_IDENTITY_MISMATCH")
    probabilities = validate_probabilities(outcome_space, forecast.probabilities)
    digest = str(forecast.source_history_digest or "")
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_HISTORY_DIGEST_INVALID")
    features = dict(forecast.features)
    if not features:
        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_FEATURES_MISSING")
    hashed: dict[str, Any] = {"features": features, "history": digest}
    bound: dict[str, Any] = {}
    if bound_calibrator_id:
        # The database guard derives selected_outcome and calibrated_lower_bound
        # from the registered bins; the caller only names the calibrator. The
        # name is part of the payload digest, so an event captured before the
        # bound existed gets one new pregame capture that carries it.
        hashed["bound_calibrator_id"] = bound_calibrator_id
        bound = {"bound_calibrator_id": bound_calibrator_id}
    return {
        "registration_id": registration["registration_id"],
        "sport": registration["sport"],
        "league": registration["league"],
        "official_event_id": event.official_event_id,
        "event_start_time_utc": event.event_start_time_utc.isoformat(),
        "home_participant": event.home_participant,
        "away_participant": event.away_participant,
        "identity_provider": event.identity_provider,
        "model_artifact_version": candidate["model_artifact_version"],
        "artifact_checksum": candidate["artifact_checksum"],
        "probabilities": probabilities,
        "features": features,
        "feature_payload_sha256": _sha256_json(hashed),
        "source_history_digest": digest,
        **bound,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _pending_settlements(db: Any, adapter: SportAdapter, registration: Mapping[str, Any],
                         now: datetime) -> list[Mapping[str, Any]]:
    captured = _read_all(
        lambda: db.table(CAPTURE_TABLE).select("capture_id,official_event_id,event_start_time_utc")
        .eq("registration_id", registration["registration_id"])
        .lt("event_start_time_utc", (now - SETTLEMENT_GRACE).isoformat())
        .gt("event_start_time_utc", (now - SETTLEMENT_LOOKBACK).isoformat())
    )
    by_event: dict[str, Mapping[str, Any]] = {}
    for row in captured:
        by_event.setdefault(str(row["official_event_id"]), row)
    event_ids = sorted(by_event)
    done: set[str] = set()
    for start in range(0, len(event_ids), EVENT_ID_BATCH):  # ids travel in the URL
        done.update(str(row["official_event_id"]) for row in _rows(
            db.table(SETTLEMENT_TABLE).select("official_event_id")
            .eq("sport", adapter.sport).eq("league", adapter.league)
            .in_("official_event_id", event_ids[start:start + EVENT_ID_BATCH]).execute()
        ))
    return [row for event_id, row in sorted(by_event.items()) if event_id not in done]


def _write_settlements(db: Any, rows: Sequence[dict[str, Any]], blocked: dict[str, int]) -> int:
    """Insert one batch; if the database rejects it, retry each row alone.

    A batch is all-or-nothing, so one bad row costs a retry, never the others.
    """
    try:
        db.table(SETTLEMENT_TABLE).insert(list(rows)).execute()
        return len(rows)
    except Exception:  # noqa: BLE001 - each row reports its own code below
        pass
    written = 0
    for row in rows:
        try:
            db.table(SETTLEMENT_TABLE).insert(row).execute()
            written += 1
        except Exception as exc:  # noqa: BLE001
            key = "FORWARD_EVIDENCE_SETTLEMENT_DUPLICATE" if _is_duplicate(exc) else "FORWARD_EVIDENCE_SETTLEMENT_WRITE_FAILED"
            blocked[key] = blocked.get(key, 0) + 1
    return written


# Owner decision 2026-12-07 14:14 UTC (Greg, #1952): NHL moneyline is gated by
# the NFL moneyline forward gate (v17.nfl_forward_shadow.calibration_health)
# with a 50-game graded minimum instead of 100. Evidence for independent
# certification only: it never publishes, promotes or certifies.
# Owner decision 2026-12-07 ~23:45 UTC (Greg, #433 moneyline build): NCAAB
# uses the same gate with a 200-game graded minimum (one graded row per game:
# the graded view keeps the latest pregame capture per event).
FORWARD_GATE_POLICIES: dict[str, dict[str, Any]] = {
    "NHL": {"policy_id": "NHL_FORWARD_GATE_V1_OWNER_2026_12_07", "min_forward": 50},
    "NCAAB": {"policy_id": "NCAAB_FORWARD_GATE_V1_OWNER_2026_12_07", "min_forward": 200},
    # Greg 2026-12-08 19:43 UTC: "Let's do 200 games" (same thresholds as NFL/NHL/NCAAB).
    "NCAAF": {"policy_id": "NCAAF_FORWARD_GATE_V1_OWNER_2026_12_08", "min_forward": 200},
}
FORWARD_GATE_SCHEMA_VERSION = "V17_FORWARD_CERTIFICATION_GATE_V1"


def _selected(row: Mapping[str, Any]) -> tuple[float, int] | None:
    """Selected side = the higher-probability team (ties: HOME); hit = it won."""
    probs = row.get("probabilities")
    if not isinstance(probs, Mapping):
        return None
    try:
        home, away = float(probs["HOME"]), float(probs["AWAY"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0.0 < home < 1.0 and 0.0 < away < 1.0) or row.get("outcome") not in ("HOME", "AWAY"):
        return None
    side, p = ("HOME", home) if home >= away else ("AWAY", away)
    return p, int(row["outcome"] == side)


def _selected_outcome(row: Mapping[str, Any]) -> str | None:
    probs = row.get("probabilities")
    try:
        return "HOME" if float(probs["HOME"]) >= float(probs["AWAY"]) else "AWAY"  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return None


def _selected_ece(pairs: Sequence[tuple[float, int]], bins: int = 10) -> float:
    total, error = len(pairs), 0.0
    for index in range(bins):
        lo, hi = index / bins, (index + 1) / bins
        bucket = [(p, y) for p, y in pairs if lo <= p < hi or (index == bins - 1 and p == 1.0)]
        if bucket:
            mean_p = sum(p for p, _ in bucket) / len(bucket)
            hit = sum(y for _, y in bucket) / len(bucket)
            error += (len(bucket) / total) * abs(mean_p - hit)
    return float(error)


def forward_certification_gate(rows: Sequence[Mapping[str, Any]], *, sport: str,
                               min_forward: int, policy_id: str) -> dict[str, Any]:
    """NFL forward-gate thresholds applied to binary forward-evidence grades.

    Brier and log loss are the graded view's own values; ECE, bias and the
    lower-bound gap use the selected side, as the NFL gate does. Rows without a
    calibrated lower bound fail closed (research candidates carry none).
    """
    base = {"schema_version": FORWARD_GATE_SCHEMA_VERSION, "policy_id": policy_id, "sport": sport,
            "minimum_forward_required": int(min_forward), "can_execute": False,
            "probability_publishable": False}
    pairs = [pair for pair in (_selected(row) for row in rows) if pair is not None]
    invalid = len(rows) - len(pairs)
    n = len(pairs)
    if invalid:
        return {**base, "graded_n": len(rows), "status": "FAIL",
                "certification_recommendation": "DO_NOT_CERTIFY_YET",
                "blockers": [f"FORWARD_GRADE_ROWS_INVALID_{invalid}"]}
    if n == 0:
        return {**base, "graded_n": 0, "status": "INSUFFICIENT_FORWARD_EVIDENCE",
                "certification_recommendation": "DO_NOT_CERTIFY_YET",
                "blockers": [f"FORWARD_GRADED_N_0_LT_{int(min_forward)}"]}
    brier = sum(float(row["brier"]) for row in rows) / n
    log_loss = sum(float(row["log_loss"]) for row in rows) / n
    mean_p = sum(p for p, _ in pairs) / n
    hit_rate = sum(y for _, y in pairs) / n
    lowers = [row.get("calibrated_lower_bound") for row in rows]
    has_lower = all(isinstance(v, (int, float)) and 0.0 < float(v) < 1.0 for v in lowers)
    metrics: dict[str, Any] = {
        "graded_n": n, "brier": float(brier), "log_loss": float(log_loss),
        "ece": _selected_ece(pairs), "calibration_bias": float(mean_p - hit_rate),
        "mean_predicted_probability": float(mean_p), "observed_hit_rate": float(hit_rate),
        "lower_bound_reliability_gap": (float(hit_rate - sum(float(v) for v in lowers) / n)
                                        if has_lower else None),
    }
    if n < int(min_forward):
        return {**base, **metrics, "status": "INSUFFICIENT_FORWARD_EVIDENCE",
                "certification_recommendation": "DO_NOT_CERTIFY_YET",
                "blockers": [f"FORWARD_GRADED_N_{n}_LT_{int(min_forward)}"]}
    blockers: list[str] = []
    if not brier < 0.25:
        blockers.append("FORWARD_BRIER_NOT_BELOW_0_25")
    if not log_loss < math.log(2):
        blockers.append("FORWARD_LOG_LOSS_NOT_BELOW_LOG2")
    if not metrics["ece"] <= 0.12:
        blockers.append("FORWARD_ECE_ABOVE_0_12")
    if not abs(metrics["calibration_bias"]) <= 0.08:
        blockers.append("FORWARD_CALIBRATION_BIAS_ABOVE_0_08")
    if metrics["lower_bound_reliability_gap"] is None:
        blockers.append("FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE")
    elif metrics["lower_bound_reliability_gap"] < -0.03:
        blockers.append("FORWARD_LOWER_BOUND_RELIABILITY_FAILED")
    return {**base, **metrics, "status": "PASS" if not blockers else "FAIL",
            "certification_recommendation": "FORWARD_EVIDENCE_PASS" if not blockers else "DO_NOT_CERTIFY_YET",
            "blockers": blockers}


# Owner decision 2026-12-08 18:38 UTC (Greg, #433): games graded before the
# bound existed count toward the gate, scored after the fact with the same
# frozen, digest-verified bins. Games captured with the bound are tracked as a
# separate live check; once that check reaches the policy minimum, its FAIL
# fails the gate.
RETROSPECTIVE_BOUND_DECISION = "GREG_2026_12_08_1838_UTC_RETROSPECTIVE_FROZEN_BOUND"


def _bound_cohorts(rows: Sequence[Mapping[str, Any]], bound_calibrator_id: str,
                   bins: Sequence[Mapping[str, Any]] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """(prospective rows, retrospective rows, rows excluded for another calibrator)."""
    prospective, retrospective, other = [], [], 0
    for row in rows:
        stored = row.get("bound_calibrator_id")
        if stored == bound_calibrator_id:
            prospective.append(dict(row))
        elif stored in (None, "") and bins:
            item = dict(row)
            try:
                item["selected_outcome"], item["calibrated_lower_bound"] = bound_lower_bound(item["probabilities"], bins)
            except (ForwardEvidenceBlocked, KeyError, TypeError, ValueError):
                item["calibrated_lower_bound"] = None  # an invalid row fails the gate closed
            item["bound_cohort"] = "RETROSPECTIVE_FROZEN_BOUND"
            retrospective.append(item)
        elif stored not in (None, ""):
            other += 1
    return prospective, retrospective, other


def _holdout_cohort(holdout_rows: Sequence[Mapping[str, Any]], forward_ids: set[str],
                    bins: Sequence[Mapping[str, Any]] | None) -> tuple[list[dict[str, Any]], int]:
    """Holdout replay rows graded like the view, minus games already captured forward."""
    cohort, overlap = [], 0
    for row in holdout_rows:
        event_id = str(row["official_event_id"])
        if event_id in forward_ids:
            overlap += 1
            continue
        home = float(row["probabilities"]["HOME"])
        outcome = row["outcome"]
        p_out = home if outcome == "HOME" else 1.0 - home
        item = {"official_event_id": event_id, "probabilities": dict(row["probabilities"]), "outcome": outcome,
                "outcome_probability": p_out, "brier": (home - (1.0 if outcome == "HOME" else 0.0)) ** 2,
                "log_loss": -math.log(max(p_out, 1e-15)), "bound_cohort": "HOLDOUT_REPLAY"}
        try:
            item["selected_outcome"], item["calibrated_lower_bound"] = bound_lower_bound(item["probabilities"], bins or [])
        except (ForwardEvidenceBlocked, KeyError, TypeError, ValueError):
            item["calibrated_lower_bound"] = None  # an invalid row fails the gate closed
        cohort.append(item)
    return cohort, overlap


def _require_nhl_replay(gate: dict[str, Any], *, sport: str, registration: Mapping[str, Any],
                        policy: Mapping[str, Any], bound_calibrator_id: str | None,
                        bound_bins: Sequence[Mapping[str, Any]] | None,
                        holdout_rows: Sequence[Mapping[str, Any]] | None,
                        holdout_replay_id: str | None, holdout_status: str | None) -> None:
    """Require full independent replay proof; overlap affects only aggregate accounting."""
    if sport != "NHL" or (holdout_replay_id != NHL_HOLDOUT_REPLAY_ID
                          and str(registration.get("registration_id")) != "86fc62fd-7469-4971-9497-f9391b2efdd9"):
        return
    blockers = list(gate.get("blockers", []))
    gate["holdout_replay_resolver_status"] = holdout_status
    gate["holdout_replay_id"] = holdout_replay_id
    gate["holdout_decision"] = NHL_HOLDOUT_REPLAY_DECISION
    gate["holdout_replay_full_n"] = 0
    gate.pop("holdout_replay_check", None)
    if holdout_status != "ACTIVE" or holdout_replay_id != NHL_HOLDOUT_REPLAY_ID:
        blockers.append("NHL_HOLDOUT_REPLAY_PROOF_UNAVAILABLE")
        if holdout_status and holdout_status != "ACTIVE":
            blockers.append(holdout_status)
    elif not bound_calibrator_id or not bound_bins:
        blockers.append("NHL_HOLDOUT_REPLAY_BOUND_UNAVAILABLE")
    elif not holdout_rows:
        blockers.append("NHL_HOLDOUT_REPLAY_COMPLETE_COHORT_REQUIRED")
    else:
        # The resolver verifies digest and binding. The scorecard also refuses
        # an incomplete or duplicate cohort, even if aggregate metrics pass.
        try:
            if len(holdout_rows) != 1226 or len({str(row["official_event_id"]) for row in holdout_rows}) != 1226:
                blockers.append("NHL_HOLDOUT_REPLAY_COMPLETE_COHORT_REQUIRED")
            full_replay, _ = _holdout_cohort(holdout_rows, set(), bound_bins)
            replay = forward_certification_gate(full_replay, sport=sport,
                                               min_forward=policy["min_forward"], policy_id=policy["policy_id"])
            gate["holdout_replay_check"] = replay
            gate["holdout_replay_full_n"] = len(full_replay)
            if replay["status"] != "PASS":
                blockers.append("NHL_HOLDOUT_REPLAY_CHECK_FAILED")
        except (KeyError, TypeError, ValueError, OverflowError):
            blockers.append("FORWARD_HOLDOUT_REPLAY_ROW_INVALID")
    if blockers != list(gate.get("blockers", [])):
        gate.update(status="FAIL", certification_recommendation="DO_NOT_CERTIFY_YET",
                    blockers=list(dict.fromkeys(blockers)))


def scorecard(db: Any, registration: Mapping[str, Any], *,
              bound_calibrator_id: str | None = None,
              bound_bins: Sequence[Mapping[str, Any]] | None = None,
              holdout_rows: Sequence[Mapping[str, Any]] | None = None,
              holdout_replay_id: str | None = None,
              holdout_status: str | None = None) -> dict[str, Any]:
    columns = "capture_id,official_event_id,brier,log_loss,outcome_probability,probabilities,outcome"
    if bound_calibrator_id:
        columns += ",bound_calibrator_id,selected_outcome,calibrated_lower_bound"
    rows = _read_all(
        lambda: db.table(GRADED_VIEW).select(columns)
        .eq("registration_id", registration["registration_id"])
    )
    captured = _read_all(
        lambda: db.table(CAPTURE_TABLE).select("capture_id,official_event_id")
        .eq("registration_id", registration["registration_id"])
    )
    n = len(rows)
    card: dict[str, Any] = {
        "graded_n": n,
        "captured_events": len({str(row["official_event_id"]) for row in captured}),
        "capture_rows": len(captured),
        # Research candidates carry no calibrated lower bound; certification needs
        # one. A frozen bound calibrator supplies it (see the gate below).
        "lower_bound": (f"FROZEN_BOUND_CALIBRATOR:{bound_calibrator_id}" if bound_calibrator_id
                        else "NOT_AVAILABLE_RESEARCH_CANDIDATE"),
        "can_execute": False,
    }
    if n:
        card["brier"] = sum(float(row["brier"]) for row in rows) / n
        card["log_loss"] = sum(float(row["log_loss"]) for row in rows) / n
        card["mean_outcome_probability"] = sum(float(row["outcome_probability"]) for row in rows) / n
        homes = [float(row["probabilities"]["HOME"]) for row in rows]
        card["mean_home_probability"] = sum(homes) / n
        card["observed_home_rate"] = sum(1 for row in rows if row["outcome"] == "HOME") / n
        card["home_calibration_bias"] = card["mean_home_probability"] - card["observed_home_rate"]
    policy = FORWARD_GATE_POLICIES.get(str(registration.get("sport") or "").upper())
    if policy is not None:
        sport = str(registration.get("sport")).upper()
        if not bound_calibrator_id:
            gate = forward_certification_gate(
                rows, sport=sport, min_forward=policy["min_forward"], policy_id=policy["policy_id"])
            _require_nhl_replay(gate, sport=sport, registration=registration, policy=policy,
                            bound_calibrator_id=bound_calibrator_id, bound_bins=bound_bins,
                            holdout_rows=holdout_rows, holdout_replay_id=holdout_replay_id,
                            holdout_status=holdout_status)
            card["certification_gate"] = gate
            return card
        prospective, retrospective, other = _bound_cohorts(rows, bound_calibrator_id, bound_bins)
        holdout, overlap = ([], 0)
        if holdout_rows and bound_bins:
            holdout, overlap = _holdout_cohort(
                holdout_rows, {str(row["official_event_id"]) for row in rows}, bound_bins)
        gate = forward_certification_gate(
            [*holdout, *retrospective, *prospective], sport=sport,
            min_forward=policy["min_forward"], policy_id=policy["policy_id"])
        live = forward_certification_gate(
            prospective, sport=sport, min_forward=policy["min_forward"], policy_id=policy["policy_id"])
        blockers = list(gate.get("blockers", []))
        mismatched = sum(1 for row in prospective if (_selected_outcome(row) or "") != row.get("selected_outcome"))
        if mismatched:
            blockers.append(f"FORWARD_BOUND_SELECTED_SIDE_MISMATCH_{mismatched}")
        if live["status"] == "FAIL":  # only reachable at or above the policy minimum
            blockers.append("FORWARD_PROSPECTIVE_LIVE_CHECK_FAILED")
        if not bound_bins and any(row.get("bound_calibrator_id") in (None, "") for row in rows):
            blockers.append("FORWARD_BOUND_BINS_UNAVAILABLE_FOR_RETROSPECTIVE_COHORT")
        if blockers != list(gate.get("blockers", [])):
            gate.update(status="FAIL", certification_recommendation="DO_NOT_CERTIFY_YET", blockers=blockers)
        if holdout:
            replay = forward_certification_gate(
                holdout, sport=sport, min_forward=policy["min_forward"], policy_id=policy["policy_id"])
            gate.update(
                holdout_replay_id=holdout_replay_id, holdout_replay_n=len(holdout),
                holdout_replay_overlap_excluded=overlap,
                holdout_decision=(NHL_HOLDOUT_REPLAY_DECISION if holdout_replay_id == NHL_HOLDOUT_REPLAY_ID
                                  else HOLDOUT_REPLAY_DECISION),
                holdout_replay_check={key: replay.get(key) for key in (
                    "status", "graded_n", "blockers", "brier", "log_loss", "ece", "calibration_bias",
                    "lower_bound_reliability_gap") if key in replay})
        if sport == "NHL" and (holdout_replay_id == NHL_HOLDOUT_REPLAY_ID or
                str(registration.get("registration_id")) == "86fc62fd-7469-4971-9497-f9391b2efdd9"):
            gate.update(holdout_replay_n=len(holdout), holdout_replay_overlap_excluded=overlap)
        _require_nhl_replay(gate, sport=sport, registration=registration, policy=policy,
                            bound_calibrator_id=bound_calibrator_id, bound_bins=bound_bins,
                            holdout_rows=holdout_rows, holdout_replay_id=holdout_replay_id,
                            holdout_status=holdout_status)
        gate.update(
            cohort=("HOLDOUT_REPLAY_PLUS_RETROSPECTIVE_FROZEN_BOUND_PLUS_PROSPECTIVE" if holdout
                    else "RETROSPECTIVE_FROZEN_BOUND_PLUS_PROSPECTIVE"),
            cohort_decision=RETROSPECTIVE_BOUND_DECISION,
            bound_calibrator_id=bound_calibrator_id,
            retrospective_n=len(retrospective), prospective_n=len(prospective),
            excluded_other_calibrator=other,
            live_check={key: live.get(key) for key in (
                "status", "graded_n", "minimum_forward_required", "blockers", "brier", "log_loss", "ece",
                "calibration_bias", "lower_bound_reliability_gap") if key in live},
        )
        card["certification_gate"] = gate
    return card


def run_forward_evidence(
    db: Any,
    adapter: SportAdapter,
    *,
    now: datetime | None = None,
    horizon: timedelta = timedelta(days=DEFAULT_HORIZON_DAYS),
    capture: bool = True,
    capture_skip_reason: str | None = None,
) -> dict[str, Any]:
    """Run one sport end to end. Never raises; the receipt carries the outcome."""
    now = _aware(now or datetime.now(timezone.utc))
    receipt: dict[str, Any] = {
        "schema_version": "V17_FORWARD_EVIDENCE_RECEIPT_V1",
        "sport": adapter.sport,
        "league": adapter.league,
        "market_family": adapter.market_family,
        "model_family": adapter.model_family,
        "as_of_utc": now.isoformat(),
        "status": "STARTED",
        "events_considered": 0,
        "captured": 0,
        "duplicate": 0,
        "blocked_by_code": {},
        "settled": 0,
        "settlement_blocked_by_code": {},
        **_INERT,
    }
    blocked: dict[str, int] = receipt["blocked_by_code"]
    settle_blocked: dict[str, int] = receipt["settlement_blocked_by_code"]
    try:
        registration = ensure_registration(db, adapter, now)
        receipt["registration_id"] = registration["registration_id"]
        receipt["frozen_artifact_checksum"] = registration["artifact_checksum"]
        receipt["frozen_model_artifact_version"] = registration["model_artifact_version"]
        bound = resolve_bound_calibrator(db, adapter, registration)
        bound_bins = bound.pop("_bins", None)
        if bound["status"] != "NOT_CONFIGURED":
            receipt["bound_calibrator"] = bound
        bound_id = bound.get("bound_calibrator_id") if bound["status"] == "ACTIVE" else None
        holdout = resolve_holdout_replay(adapter, registration)
        holdout_rows = holdout.pop("_rows", None)
        if holdout["status"] != "NOT_CONFIGURED":
            receipt["holdout_replay"] = holdout
        if capture:
            candidate = load_frozen_candidate(db, registration)
            try:
                adapter.verify_candidate(candidate, now)
            except Exception as exc:  # noqa: BLE001
                raise ForwardEvidenceBlocked(_code(exc, "FORWARD_EVIDENCE_FROZEN_CANDIDATE_INVALID")) from exc
            events = list(adapter.upcoming_events(db, now, horizon))[:MAX_EVENTS_PER_RUN]
            receipt["events_considered"] = len(events)
            context = adapter.load_context(db, now) if events else None
            for event in events:
                try:
                    if not now < event.event_start_time_utc <= now + horizon:
                        raise ForwardEvidenceBlocked("FORWARD_EVIDENCE_EVENT_OUTSIDE_WINDOW")
                    forecast = adapter.score(event, context, candidate, now)
                    row = capture_row(registration, candidate, event, forecast, adapter.outcome_space,
                                      bound_calibrator_id=bound_id)
                except Exception as exc:  # noqa: BLE001 - isolate each event
                    key = _code(exc, f"FORWARD_EVIDENCE_SCORE_{type(exc).__name__.upper()}")
                    blocked[key] = blocked.get(key, 0) + 1
                    continue
                try:
                    db.table(CAPTURE_TABLE).insert(row).execute()
                    receipt["captured"] += 1
                except Exception as exc:  # noqa: BLE001
                    if _is_duplicate(exc):
                        receipt["duplicate"] += 1
                    else:
                        blocked["FORWARD_EVIDENCE_CAPTURE_WRITE_FAILED"] = (
                            blocked.get("FORWARD_EVIDENCE_CAPTURE_WRITE_FAILED", 0) + 1)
        else:
            receipt["capture_skipped_reason"] = capture_skip_reason or "CAPTURE_DISABLED_BY_CALLER"

        finals: list[dict[str, Any]] = []
        for row in adapter.settlements(db, _pending_settlements(db, adapter, registration, now)):
            if row.get("blocked_code"):
                key = str(row["blocked_code"])
                settle_blocked[key] = settle_blocked.get(key, 0) + 1
                continue
            finals.append({**row, "sport": adapter.sport, "league": adapter.league, "can_execute": False})
        for start in range(0, len(finals), SETTLEMENT_BATCH):
            receipt["settled"] += _write_settlements(db, finals[start:start + SETTLEMENT_BATCH], settle_blocked)
        receipt["scorecard"] = scorecard(
            db, registration, bound_calibrator_id=bound_id, bound_bins=bound_bins if bound_id else None,
            holdout_rows=holdout_rows if bound_id and holdout["status"] == "ACTIVE" else None,
            holdout_replay_id=getattr(adapter, "holdout_replay_id", None),
            holdout_status=holdout["status"])
        receipt["status"] = "FORWARD_EVIDENCE_UPDATED"
    except ForwardEvidenceBlocked as exc:
        receipt["status"] = "BLOCKED"
        receipt["code"] = exc.code
    except Exception as exc:  # noqa: BLE001 - never raise into maintenance
        receipt["status"] = "FAILED"
        receipt["code"] = _code(exc, f"FORWARD_EVIDENCE_{type(exc).__name__.upper()}")
    receipt.update(_INERT)
    return receipt
