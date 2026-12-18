"""Durable WOW V17 Scout Brain persistence.

Research/discovery only. This module never creates model probabilities and never
executes wagers. It persists the additive sport-team handoff into the private
wow_scout schema so research can accumulate across days.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from typing import Any

import psycopg

ALLOWED_STATUSES = {
    "WATCH", "RESEARCH_INTEREST_LOW", "RESEARCH_INTEREST_MEDIUM",
    "RESEARCH_INTEREST_HIGH", "QUARANTINED", "NO_INTEREST",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def database_url() -> str:
    url = os.environ.get("WOW_SCOUT_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("WOW_SCOUT_DATABASE_URL_UNCONFIGURED")
    return url


def _evidences(row: dict[str, Any]) -> list[dict[str, Any]]:
    evidence = row.get("market_evidence")
    if isinstance(evidence, list):
        return [item for item in evidence if isinstance(item, dict) and item]
    if isinstance(evidence, dict) and evidence:
        return [evidence]
    return []


def stable_candidate_id(row: dict[str, Any]) -> str:
    evidence = row.get("market_evidence") if isinstance(row.get("market_evidence"), dict) else {}
    raw = "|".join(str(x or "") for x in (
        row.get("sport_key"), row.get("official_event_id"), row.get("route"),
        evidence.get("market_key"), evidence.get("description"), evidence.get("outcome_name"), evidence.get("point"),
    ))
    return "scout_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def stable_source_snapshot_id(row: dict[str, Any], evidence: dict[str, Any]) -> tuple[str, str, str]:
    """Return deterministic snapshot id, payload JSON, and payload hash.

    The snapshot identity is based only on the evidence payload plus its provider,
    sport, and capability. It is therefore reusable across candidates that point
    to the same immutable research observation while remaining independent of
    candidate identity or any model probability.
    """
    payload = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    provider = str(evidence.get("source_provider") or evidence.get("bookmaker") or evidence.get("bookmaker_title") or "UNKNOWN")
    capability = "MARKET_EVIDENCE"
    raw = "|".join((provider, str(row.get("sport_key") or "UNKNOWN"), capability, payload_hash))
    return "source_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24], payload, payload_hash


def stage_for(row: dict[str, Any]) -> str:
    cycle = row.get("research_cycle") or []
    return str(cycle[-1] if cycle else "DISCOVERY")


def priority_score(row: dict[str, Any]) -> float:
    evidence_count = len(_evidences(row))
    edge_count = len(row.get("edge_classes") or [])
    red_count = len(row.get("required_red_team_checks") or [])
    return min(100.0, 35.0 + min(evidence_count, 20) * 2.0 + min(edge_count, 10) * 2.0 + min(red_count, 10) * 0.5)


def normalize_status(row: dict[str, Any]) -> str:
    status = str(row.get("research_status") or "WATCH")
    return status if status in ALLOWED_STATUSES else "WATCH"


def compact_history_snapshot(row: dict[str, Any]) -> dict[str, Any]:
    """Keep the research snapshot while referencing separately persisted evidence.

    Market evidence is already stored in observations, source_snapshots and
    candidate_source_links. Copying it into every candidate_history row creates
    a second large JSONB copy without adding provenance.
    """
    evidence_slice = row.get("evidence_slice")
    raw_total = evidence_slice.get("total") if isinstance(evidence_slice, dict) else None
    if raw_total is None:
        evidence_count = len(_evidences(row))
    else:
        if isinstance(raw_total, bool):
            raise ValueError("SCOUT_EVIDENCE_TOTAL_INVALID")
        try:
            numeric_total = float(raw_total)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("SCOUT_EVIDENCE_TOTAL_INVALID") from exc
        if not numeric_total.is_integer() or numeric_total < 0:
            raise ValueError("SCOUT_EVIDENCE_TOTAL_INVALID")
        evidence_count = int(numeric_total)

    snapshot = {
        key: value for key, value in row.items()
        if key not in {"market_evidence", "evidence_slice"}
    }
    snapshot["evidence_row_count"] = evidence_count
    snapshot["evidence_reference"] = (
        "wow_scout.observations,wow_scout.source_snapshots,wow_scout.candidate_source_links"
    )
    snapshot["can_execute"] = False
    return snapshot


def observation_rows(candidate_id: str, row: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Persist a readable evidence summary and keep the full payload in provenance.

    source_snapshots.payload is the sole authoritative full source record.
    The observation keeps a readable summary and the source payload checksum;
    candidate_source_links resolves the candidate to its immutable snapshot.
    evidence_value remains empty to avoid a second payload copy.
    """
    items: list[tuple[Any, ...]] = []
    for e in _evidences(row):
        _snapshot_id, _payload, payload_hash = stable_source_snapshot_id(row, e)
        summary = {
            "provider": str(e.get("source_provider") or e.get("bookmaker") or e.get("bookmaker_title") or "UNKNOWN"),
            "market_key": e.get("market_key"),
            "outcome_name": e.get("outcome_name"),
            "description": e.get("description"),
            "point": e.get("point"),
            "price": e.get("price"),
            "observed_at": (
                e.get("market_last_update")
                or e.get("bookmaker_last_update")
                or e.get("captured_at")
            ),
        }
        text = json.dumps(summary, sort_keys=True, separators=(",", ":"))
        items.append((
            candidate_id, "MARKET_SCOUT", stage_for(row), "SPORTSBOOK",
            str(e.get("source_provider") or e.get("bookmaker") or e.get("bookmaker_title") or "UNKNOWN"),
            "MARKET_EVIDENCE", text, "{}", False, False, payload_hash,
        ))
    return items


_PERSISTED_SNAPSHOT_CACHE_MAX = 4096
# Maps snapshot_id -> (payload_hash, source_status, source_code, source_http_status, earliest_observed_iso_or_none)
_PERSISTED_SNAPSHOT_CACHE: OrderedDict[str, tuple[str, str, Any, Any, str | None]] = OrderedDict()
_PERSISTED_LINK_CACHE: OrderedDict[tuple[str, str], bool] = OrderedDict()
_PERSISTED_CACHE_LOCK = threading.Lock()


def clear_persisted_snapshot_cache() -> None:
    """Clear bounded in-process Scout snapshot/link dedup caches."""
    with _PERSISTED_CACHE_LOCK:
        _PERSISTED_SNAPSHOT_CACHE.clear()
        _PERSISTED_LINK_CACHE.clear()


def _parse_observed_iso(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return str(value).strip()


def _is_noop_snapshot_write(
    snapshot_id: str,
    payload_hash: str,
    source_status: str,
    source_code: Any,
    source_http_status: Any,
    observed_at: Any,
) -> bool:
    """Return True only when an identical snapshot signature is already persisted
    and the incoming observed_at does not precede the stored earliest timestamp."""
    obs_iso = _parse_observed_iso(observed_at)
    with _PERSISTED_CACHE_LOCK:
        cached = _PERSISTED_SNAPSHOT_CACHE.get(snapshot_id)
        if cached is None:
            return False
        c_hash, c_status, c_code, c_http, c_obs = cached
        if (c_hash, c_status, c_code, c_http) != (payload_hash, source_status, source_code, source_http_status):
            return False
        # Preserve earliest observed_at chronology: if incoming timestamp is earlier
        # (or arrives when previously None), we MUST write through.
        if obs_iso is not None and (c_obs is None or obs_iso < c_obs):
            return False
        _PERSISTED_SNAPSHOT_CACHE.move_to_end(snapshot_id)
        return True


def _record_persisted_snapshot(
    snapshot_id: str,
    payload_hash: str,
    source_status: str,
    source_code: Any,
    source_http_status: Any,
    observed_at: Any,
) -> None:
    obs_iso = _parse_observed_iso(observed_at)
    with _PERSISTED_CACHE_LOCK:
        existing = _PERSISTED_SNAPSHOT_CACHE.get(snapshot_id)
        if existing is not None and existing[0] == payload_hash and existing[4] is not None:
            if obs_iso is None or existing[4] < obs_iso:
                obs_iso = existing[4]
        _PERSISTED_SNAPSHOT_CACHE[snapshot_id] = (
            payload_hash, source_status, source_code, source_http_status, obs_iso
        )
        _PERSISTED_SNAPSHOT_CACHE.move_to_end(snapshot_id)
        while len(_PERSISTED_SNAPSHOT_CACHE) > _PERSISTED_SNAPSHOT_CACHE_MAX:
            _PERSISTED_SNAPSHOT_CACHE.popitem(last=False)


def _persist_source_provenance(
    cur: Any,
    candidate_id: str,
    row: dict[str, Any],
    *,
    batch_written_snapshots: dict[str, tuple[str, str, Any, Any, str | None]] | None = None,
    batch_written_links: set[tuple[str, str]] | None = None,
    skip_telemetry: dict[str, int] | None = None,
) -> tuple[int, int]:
    snapshots = 0
    links = 0
    sport = str(row.get("sport_key") or "UNKNOWN")
    for evidence in _evidences(row):
        snapshot_id, payload, payload_hash = stable_source_snapshot_id(row, evidence)
        provider = str(evidence.get("source_provider") or evidence.get("bookmaker") or evidence.get("bookmaker_title") or "UNKNOWN")
        source_class = str(evidence.get("source_class") or "SPORTSBOOK_FEED")
        observed_at = (
            evidence.get("market_last_update")
            or evidence.get("bookmaker_last_update")
            or evidence.get("captured_at")
            or None  # no wall-clock fallback: SQL keeps the stored observed_at, or now() on first insert
        )
        source_status = str(row.get("market_evidence_status") or "AVAILABLE")
        source_code = evidence.get("source_code") or evidence.get("primary_source_failure")
        source_http_status = evidence.get("source_http_status")
        obs_iso = _parse_observed_iso(observed_at)

        # Skip redundant no-op upserts when identical snapshot is already written in this batch
        # or persisted in-process, while strictly preserving earliest observed_at chronology.
        batch_hit = False
        if batch_written_snapshots is not None and snapshot_id in batch_written_snapshots:
            b_hash, b_status, b_code, b_http, b_obs = batch_written_snapshots[snapshot_id]
            if (b_hash, b_status, b_code, b_http) == (payload_hash, source_status, source_code, source_http_status):
                if obs_iso is None or (b_obs is not None and obs_iso >= b_obs):
                    batch_hit = True

        if batch_hit or _is_noop_snapshot_write(
            snapshot_id, payload_hash, source_status, source_code, source_http_status, observed_at
        ):
            if skip_telemetry is not None:
                skip_telemetry["source_snapshots_skipped_noop"] = skip_telemetry.get("source_snapshots_skipped_noop", 0) + 1
        else:
            cur.execute("""
                insert into wow_scout.source_snapshots
                (snapshot_id,provider,sport_key,capability,source_class,observed_at,source_status,source_code,source_http_status,
                 payload,payload_hash,prediction_authority,can_execute)
                values (%s,%s,%s,'MARKET_EVIDENCE',%s,
                  coalesce(%s::timestamptz,(select x.observed_at from wow_scout.source_snapshots x where x.snapshot_id = %s),now()),
                  %s,%s,%s,%s::jsonb,%s,false,false)
                on conflict (snapshot_id) do update set
                  observed_at=least(wow_scout.source_snapshots.observed_at, excluded.observed_at),
                  source_status=excluded.source_status,
                  source_code=excluded.source_code, source_http_status=excluded.source_http_status,
                  payload=excluded.payload, payload_hash=excluded.payload_hash,
                  prediction_authority=false, can_execute=false
                where (excluded.observed_at is not null and excluded.observed_at < wow_scout.source_snapshots.observed_at)
                   or wow_scout.source_snapshots.source_status is distinct from excluded.source_status
                   or wow_scout.source_snapshots.source_code is distinct from excluded.source_code
                   or wow_scout.source_snapshots.source_http_status is distinct from excluded.source_http_status
                   or wow_scout.source_snapshots.payload is distinct from excluded.payload
                   or wow_scout.source_snapshots.payload_hash is distinct from excluded.payload_hash
                   or wow_scout.source_snapshots.prediction_authority is distinct from false
                   or wow_scout.source_snapshots.can_execute is distinct from false
            """, (snapshot_id,provider,sport,source_class,observed_at,snapshot_id,source_status,source_code,source_http_status,payload,payload_hash))
            if batch_written_snapshots is not None:
                batch_written_snapshots[snapshot_id] = (
                    payload_hash, source_status, source_code, source_http_status, obs_iso
                )
            _record_persisted_snapshot(
                snapshot_id, payload_hash, source_status, source_code, source_http_status, observed_at
            )
            if skip_telemetry is not None:
                skip_telemetry["source_snapshots_written"] = skip_telemetry.get("source_snapshots_written", 0) + 1
        snapshots += 1

        link_key = (candidate_id, snapshot_id)
        with _PERSISTED_CACHE_LOCK:
            link_cached = link_key in _PERSISTED_LINK_CACHE
            if link_cached:
                _PERSISTED_LINK_CACHE.move_to_end(link_key)
        if (batch_written_links is not None and link_key in batch_written_links) or link_cached:
            if skip_telemetry is not None:
                skip_telemetry["candidate_source_links_skipped_noop"] = skip_telemetry.get("candidate_source_links_skipped_noop", 0) + 1
        else:
            cur.execute("""
                insert into wow_scout.candidate_source_links
                (candidate_id,snapshot_id,link_status,link_reason,provider_entities,prediction_authority,can_execute)
                values (%s,%s,'LINKED','DIRECT_CANDIDATE_MARKET_EVIDENCE','{}'::jsonb,false,false)
                on conflict (candidate_id,snapshot_id) do update set
                  link_status='LINKED', link_reason='DIRECT_CANDIDATE_MARKET_EVIDENCE',
                  prediction_authority=false, can_execute=false, linked_at=now()
                where wow_scout.candidate_source_links.link_status is distinct from excluded.link_status
                   or wow_scout.candidate_source_links.link_reason is distinct from excluded.link_reason
                   or wow_scout.candidate_source_links.prediction_authority is distinct from false
                   or wow_scout.candidate_source_links.can_execute is distinct from false
            """, (candidate_id,snapshot_id))
            if batch_written_links is not None:
                batch_written_links.add(link_key)
            with _PERSISTED_CACHE_LOCK:
                _PERSISTED_LINK_CACHE[link_key] = True
                _PERSISTED_LINK_CACHE.move_to_end(link_key)
                while len(_PERSISTED_LINK_CACHE) > _PERSISTED_SNAPSHOT_CACHE_MAX * 2:
                    _PERSISTED_LINK_CACHE.popitem(last=False)
            if skip_telemetry is not None:
                skip_telemetry["candidate_source_links_written"] = skip_telemetry.get("candidate_source_links_written", 0) + 1
        links += 1
    return snapshots, links


def persist_handoff(handoff: dict[str, Any], *, research_run_id: str | None = None) -> dict[str, Any]:
    model_handoff = handoff.get("model_handoff") or {}
    candidates = list(model_handoff.get("team_event_candidates") or []) + list(model_handoff.get("prop_candidates") or [])
    run_id = research_run_id or str(handoff.get("research_run_id") or handoff.get("run_id") or f"scout-brain-{int(utc_now().timestamp())}")
    changed = 0
    quarantined = 0
    source_snapshot_count = 0
    candidate_source_link_count = 0
    observation_count = 0
    sport_counts: dict[str, int] = {}
    batch_written_snapshots: dict[str, tuple[str, str, Any, Any, str | None]] = {}
    batch_written_links: set[tuple[str, str]] = set()
    skip_telemetry: dict[str, int] = {
        "source_snapshots_written": 0,
        "source_snapshots_skipped_noop": 0,
        "candidate_source_links_written": 0,
        "candidate_source_links_skipped_noop": 0,
    }

    with psycopg.connect(database_url()) as conn:
        with conn.cursor() as cur:
            for row in candidates:
                if not isinstance(row, dict):
                    continue
                cid = stable_candidate_id(row)
                sport = str(row.get("sport_key") or "UNKNOWN")
                team_value = row.get("scout_team_id") or row.get("sport_scout_team") or "GENERIC_SCOUT_TEAM"
                team = str(team_value.get("team_id") if isinstance(team_value, dict) else team_value)
                route = str(row.get("controlling_specialist_route") or row.get("controlling_specialist") or row.get("route") or "UNRESOLVED")
                status = normalize_status(row)
                quarantined += int(status == "QUARANTINED")
                sport_counts[sport] = sport_counts.get(sport, 0) + 1
                score = priority_score(row)
                single_evidence = row.get("market_evidence") if isinstance(row.get("market_evidence"), dict) else {}
                market_type = str(single_evidence.get("market_key") or ("TEAM_EVENT" if row.get("route") == "LLP_TEAM_BETTING_ENGINE" else "PROP"))
                selection = str(single_evidence.get("outcome_name") or single_evidence.get("description") or "") or None
                edge_classes = [str(x) for x in (row.get("edge_classes") or [])]
                red_flags = [str(x) for x in (row.get("red_team_flags") or [])]
                contradictory = [str(x) for x in (row.get("contradictory_evidence") or [])]
                thesis = row.get("research_thesis") or row.get("thesis")
                cur.execute("""
                    insert into wow_scout.candidates
                    (candidate_id,sport_key,scout_team,market_type,selection,event_id,canonical_event_id,commence_time,home_team,away_team,
                     controlling_specialist,research_status,research_priority_score,thesis,edge_classes,contradictory_evidence,red_team_flags,
                     data_completeness,source_freshness_score,probability,can_execute,updated_at)
                    values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,null,false,now())
                    on conflict (candidate_id) do update set
                      scout_team=excluded.scout_team, selection=excluded.selection, commence_time=excluded.commence_time,
                      home_team=excluded.home_team, away_team=excluded.away_team, controlling_specialist=excluded.controlling_specialist,
                      research_status=excluded.research_status, research_priority_score=excluded.research_priority_score,
                      thesis=coalesce(excluded.thesis,wow_scout.candidates.thesis), edge_classes=excluded.edge_classes,
                      contradictory_evidence=excluded.contradictory_evidence, red_team_flags=excluded.red_team_flags,
                      data_completeness=excluded.data_completeness, source_freshness_score=excluded.source_freshness_score,
                      probability=null, can_execute=false, updated_at=now()
                    where wow_scout.candidates.scout_team is distinct from excluded.scout_team
                       or wow_scout.candidates.selection is distinct from excluded.selection
                       or wow_scout.candidates.commence_time is distinct from excluded.commence_time
                       or wow_scout.candidates.home_team is distinct from excluded.home_team
                       or wow_scout.candidates.away_team is distinct from excluded.away_team
                       or wow_scout.candidates.controlling_specialist is distinct from excluded.controlling_specialist
                       or wow_scout.candidates.research_status is distinct from excluded.research_status
                       or wow_scout.candidates.research_priority_score is distinct from excluded.research_priority_score
                       or wow_scout.candidates.thesis is distinct from coalesce(excluded.thesis,wow_scout.candidates.thesis)
                       or wow_scout.candidates.edge_classes is distinct from excluded.edge_classes
                       or wow_scout.candidates.contradictory_evidence is distinct from excluded.contradictory_evidence
                       or wow_scout.candidates.red_team_flags is distinct from excluded.red_team_flags
                       or wow_scout.candidates.data_completeness is distinct from excluded.data_completeness
                       or wow_scout.candidates.source_freshness_score is distinct from excluded.source_freshness_score
                       or wow_scout.candidates.probability is not null
                       or wow_scout.candidates.can_execute is distinct from false
                    returning (xmax = 0) as inserted
                """, (cid,sport,team,market_type,selection,row.get("official_event_id"),row.get("canonical_event_id"),row.get("commence_time"),
                       row.get("home_team"),row.get("away_team"),route,status,score,thesis,edge_classes,contradictory,red_flags,
                       row.get("data_completeness"),row.get("source_freshness_score")))
                inserted_row = cur.fetchone()  # None when the guard suppressed an unchanged replay
                inserted = bool(inserted_row and inserted_row[0])
                changed += int(inserted)
                observations = observation_rows(cid, row)
                for obs in observations:
                    cur.execute("""
                        insert into wow_scout.observations
                        (candidate_id,agent_id,stage,source_type,source_name,evidence_type,evidence_text,evidence_value,is_contradictory,is_stale,checksum)
                        values (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
                        on conflict (candidate_id,agent_id,checksum) do nothing
                    """, obs)
                observation_count += len(observations)
                snapshot_delta, link_delta = _persist_source_provenance(
                    cur,
                    cid,
                    row,
                    batch_written_snapshots=batch_written_snapshots,
                    batch_written_links=batch_written_links,
                    skip_telemetry=skip_telemetry,
                )
                source_snapshot_count += snapshot_delta
                candidate_source_link_count += link_delta
                history_snapshot = json.dumps(
                    compact_history_snapshot(row),
                    sort_keys=True,
                    separators=(",", ":"),
                )
                cur.execute("""
                    insert into wow_scout.candidate_history
                    (candidate_id,research_run_id,research_status,research_priority_score,thesis,edge_classes,contradictory_evidence,red_team_flags,
                     data_completeness,source_freshness_score,probability,snapshot)
                    select %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,null,%s::jsonb
                    where not exists (
                        select 1 from wow_scout.candidate_history
                        where candidate_id = %s and research_run_id = %s
                    )
                """, (
                    cid,run_id,status,score,thesis,edge_classes,contradictory,red_flags,
                    row.get("data_completeness"),row.get("source_freshness_score"),history_snapshot,
                    cid,run_id,
                ))
            cur.execute("""
                insert into wow_scout.research_runs
                (research_run_id,sport_key,scout_team,stage,started_at,completed_at,status,source_snapshot,candidate_count,changed_candidate_count,quarantined_count,can_execute)
                values (%s,'MULTI','WOW_CHIEF_SCOUT','MULTISPORT_REFRESH',now(),now(),'COMPLETE',%s::jsonb,%s,%s,%s,false)
                on conflict (research_run_id) do update set completed_at=now(), status='COMPLETE', candidate_count=excluded.candidate_count,
                  changed_candidate_count=excluded.changed_candidate_count, quarantined_count=excluded.quarantined_count, can_execute=false,
                  source_snapshot=excluded.source_snapshot
            """, (run_id,json.dumps({
                "source_status": handoff.get("status"),
                "sports": sport_counts,
                "observations_seen": observation_count,
                "source_snapshots_seen": source_snapshot_count,
                "candidate_source_links_seen": candidate_source_link_count,
                "prediction_authority": False,
                "can_execute": False,
            }),len(candidates),changed,quarantined))
        conn.commit()
    return {
        "research_run_id": run_id,
        "candidate_count": len(candidates),
        "changed_candidate_count": changed,
        "quarantined_count": quarantined,
        "observation_count": observation_count,
        "source_snapshot_count": source_snapshot_count,
        "candidate_source_link_count": candidate_source_link_count,
        "source_snapshots_written": skip_telemetry["source_snapshots_written"],
        "source_snapshots_skipped_noop": skip_telemetry["source_snapshots_skipped_noop"],
        "candidate_source_links_written": skip_telemetry["candidate_source_links_written"],
        "candidate_source_links_skipped_noop": skip_telemetry["candidate_source_links_skipped_noop"],
        "sport_counts": sport_counts,
        "can_execute": False,
    }


__all__ = [
    "clear_persisted_snapshot_cache",
    "persist_handoff",
    "stable_candidate_id",
    "stable_source_snapshot_id",
]
