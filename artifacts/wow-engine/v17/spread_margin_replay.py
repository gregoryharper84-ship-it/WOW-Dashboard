"""Read-only historical replay adapter for the V17 spread-margin challenger.

This adapter consumes existing governed historical feature/game tables and emits
research receipts. It performs no schema mutation, model registration,
probability publication, or production serving change.
"""
from __future__ import annotations

from datetime import datetime, time, timezone
from hashlib import sha256
import json
import os
from time import sleep
from typing import Any, Mapping, Sequence

from v17.spread_margin_challenger import (
    CAN_EXECUTE,
    MODEL_PROGRAM,
    MarginTrainingRow,
    SpreadChallengerUnavailable,
    build_dynamic_margin_rows,
    research_receipt,
    train_margin_distribution_candidate,
)
from v17.team_state_intelligence import FEATURE_FAMILY_VERSION

PAGE_SIZE = 1000
NCAAF_PERSISTED_PAGE_SIZE = 200
NCAAF_PERSISTED_READ_TIMEOUT_RETRIES = 2
NCAAF_PERSISTED_READ_TIMEOUT_BACKOFF_SECONDS = 0.25
SUPPORTED_REPLAY_SPORTS = ("NFL", "NBA", "WNBA", "NCAAF")
NCAAF_PERSISTED_FEATURE_MODEL_FAMILY = "NCAAF_DYNAMIC_TEAM_STATE_LOGIT_V2"
NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION = "NCAAF_DYNAMIC_TEAM_STATE_FEATURES_V2"


def _hash(payload: Any) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _client():
    from supabase import create_client
    url = os.environ["SUPABASE_URL"]
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_KEY")
    if not key:
        raise RuntimeError("SUPABASE service credential unavailable")
    return create_client(url, key)


def _date_end_utc(value: Any) -> str:
    raw = str(value or "").strip()
    day = datetime.fromisoformat(raw[:10]).date()
    return datetime.combine(day, time(23, 59, 59), tzinfo=timezone.utc).isoformat()


def _dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _numeric_features(payload: Mapping[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in payload.items():
        if isinstance(value, bool):
            out[str(key)] = float(value)
        elif isinstance(value, (int, float)):
            out[str(key)] = float(value)
    if not out:
        raise SpreadChallengerUnavailable("SPREAD_REPLAY_FEATURES_EMPTY", "historical feature payload has no numeric features")
    return out


def adapt_nfl_rows(feature_rows: Sequence[Mapping[str, Any]], game_rows: Sequence[Mapping[str, Any]]) -> list[MarginTrainingRow]:
    games = {str(row["game_id"]): row for row in game_rows if row.get("game_id")}
    out: list[MarginTrainingRow] = []
    for feature in feature_rows:
        game_id = str(feature.get("game_id") or "")
        game = games.get(game_id)
        if not game or game.get("home_score") is None or game.get("away_score") is None:
            continue
        max_prior = feature.get("max_prior_gameday")
        gameday = feature.get("gameday") or game.get("gameday")
        if not max_prior or not gameday:
            continue
        features = _numeric_features(dict(feature.get("features") or {}))
        manifest = {
            "sport": "NFL", "game_id": game_id,
            "feature_schema_version": feature.get("feature_schema_version"),
            "max_prior_gameday": str(max_prior),
            "row_inputs_hash": feature.get("row_inputs_hash"),
            "source_content_sha256s": feature.get("source_content_sha256s"),
            "market_features_used": False,
            "moneyline_probability_used": False,
            "spread_line_used_as_feature": False,
        }
        out.append(MarginTrainingRow(
            event_id=game_id,
            event_start_time=_date_end_utc(gameday),
            feature_as_of=_date_end_utc(max_prior),
            margin=int(game["home_score"]) - int(game["away_score"]),
            features=features,
            source_manifest_sha256=_hash(manifest),
        ))
    return out


def adapt_basketball_rows(sport: str, feature_rows: Sequence[Mapping[str, Any]], game_rows: Sequence[Mapping[str, Any]]) -> list[MarginTrainingRow]:
    sport = str(sport).upper()
    if sport not in ("NBA", "WNBA"):
        raise SpreadChallengerUnavailable("SPREAD_REPLAY_SPORT_UNSUPPORTED", f"basketball adapter does not support {sport}")
    games = {str(row["game_id"]): row for row in game_rows if row.get("game_id")}
    out: list[MarginTrainingRow] = []
    for feature in feature_rows:
        game_id = str(feature.get("game_id") or "")
        game = games.get(game_id)
        if not game or game.get("home_score") is None or game.get("away_score") is None:
            continue
        payload = dict(feature.get("feature_payload") or {})
        raw_features = payload.get("features") if isinstance(payload.get("features"), Mapping) else {}
        features = _numeric_features(dict(raw_features or {}))
        as_of = feature.get("as_of")
        game_date = game.get("game_date") or payload.get("game_date")
        if not as_of or not game_date:
            continue
        feature_as_of = str(as_of).replace(" ", "T")
        if "+" not in feature_as_of and not feature_as_of.endswith("Z"):
            feature_as_of = feature_as_of + "+00:00"
        manifest = {
            "sport": sport, "game_id": game_id,
            "feature_schema_version": feature.get("feature_schema_version"),
            "feature_payload_sha256": feature.get("feature_payload_sha256"),
            "market_features_used": False,
            "moneyline_probability_used": False,
            "spread_line_used_as_feature": False,
        }
        out.append(MarginTrainingRow(
            event_id=game_id,
            event_start_time=_date_end_utc(game_date),
            feature_as_of=feature_as_of,
            margin=int(game["home_score"]) - int(game["away_score"]),
            features=features,
            source_manifest_sha256=_hash(manifest),
        ))
    return out


def _ncaaf_events_from_games(game_rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for row in game_rows:
        if not row.get("official_event_id") or not row.get("event_start_time"):
            continue
        if row.get("home_points") is None or row.get("away_points") is None:
            continue
        events.append({
            "event_id": str(row["official_event_id"]),
            "event_start_time": str(row["event_start_time"]),
            "season": row.get("season"),
            "home_team": str(row.get("home_team") or ""),
            "away_team": str(row.get("away_team") or ""),
            "home_score": int(row["home_points"]),
            "away_score": int(row["away_points"]),
            "source_manifest": {
                "result_source": row.get("result_source"),
                "result_source_timestamp": row.get("result_source_timestamp"),
                "training_game_id": row.get("training_game_id"),
                "market_features_used": False,
                "moneyline_probability_used": False,
                "spread_line_used_as_feature": False,
            },
        })
    return events


def adapt_ncaaf_rows(game_rows: Sequence[Mapping[str, Any]], *, min_prior_games: int = 5) -> list[MarginTrainingRow]:
    """Reconstruct leakage-safe NCAAF team-state rows from settled prior results.

    This remains the independent historical-replay reference path. Interactive
    forward scoring uses the immutable persisted dynamic-team-state rows through
    ``load_ncaaf_persisted_replay_rows`` so one current-game request does not
    reconstruct the full historical feature corpus in the shared web process.
    """
    events = _ncaaf_events_from_games(game_rows)
    if not events:
        raise SpreadChallengerUnavailable("SPREAD_REPLAY_GAMES_EMPTY", "NCAAF settled training games are unavailable")
    rows, _ = build_dynamic_margin_rows(events, sport="NCAAF", min_prior_games=min_prior_games)
    return rows


def _ncaaf_raw_event_id(value: Any) -> str:
    event_id = str(value or "").strip()
    if event_id.upper().startswith("NCAAF:"):
        event_id = event_id.split(":", 1)[1].strip()
    return event_id


def _canonical_ncaaf_refresh_manifest(feature: Mapping[str, Any]) -> dict[str, Any]:
    """Ignore only acquisition refresh time when comparing persisted event rows."""
    manifest = dict(feature.get("source_manifest") or {})
    nested = dict(manifest.get("source_manifest") or {})
    nested.pop("source_timestamp", None)
    if nested:
        manifest["source_manifest"] = nested
    elif "source_manifest" in manifest:
        manifest["source_manifest"] = {}
    return manifest


def _ncaaf_persisted_event_fingerprint(feature: Mapping[str, Any]) -> str:
    payload = {
        "event_start_time": str(feature.get("event_start_time") or ""),
        "feature_as_of": str(feature.get("feature_as_of") or ""),
        "feature_schema_version": str(feature.get("feature_schema_version") or ""),
        "model_family": str(feature.get("model_family") or ""),
        "features": dict(feature.get("features") or {}),
        "source_manifest": _canonical_ncaaf_refresh_manifest(feature),
        "market_features_used": feature.get("market_features_used"),
        "can_execute": feature.get("can_execute"),
    }
    return _hash(payload)


def adapt_ncaaf_persisted_rows(
    feature_rows: Sequence[Mapping[str, Any]],
    game_rows: Sequence[Mapping[str, Any]],
) -> list[MarginTrainingRow]:
    """Bind immutable dynamic team-state features to settled NCAAF margins.

    The persisted rows were built by the same ``build_team_state`` ->
    ``paired_matchup_features`` family used by the spread challenger.  This
    adapter validates that provenance and reconstructs the *spread* source
    manifest hash so the resulting training rows retain the same dataset
    identity as the legacy on-demand reconstruction path.
    """
    if not feature_rows:
        raise SpreadChallengerUnavailable(
            "SPREAD_REPLAY_PERSISTED_NCAAF_FEATURES_EMPTY",
            "immutable NCAAF dynamic team-state training rows are unavailable",
        )

    events = _ncaaf_events_from_games(game_rows)
    games = {str(event["event_id"]): event for event in events}
    if not games:
        raise SpreadChallengerUnavailable(
            "SPREAD_REPLAY_GAMES_EMPTY",
            "NCAAF settled training games are unavailable",
        )

    seen: dict[str, str] = {}
    out: list[MarginTrainingRow] = []
    for feature in feature_rows:
        if str(feature.get("model_family") or "") != NCAAF_PERSISTED_FEATURE_MODEL_FAMILY:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_MODEL_FAMILY_MISMATCH",
                "persisted NCAAF feature row model family does not match the governed dynamic team-state family",
            )
        if str(feature.get("feature_schema_version") or "") != NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_FEATURE_SCHEMA_MISMATCH",
                "persisted NCAAF feature row schema does not match the governed dynamic team-state schema",
            )
        if feature.get("market_features_used") is not False:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_MARKET_FEATURE_VIOLATION",
                "persisted NCAAF feature row must be market-free",
            )
        if feature.get("can_execute") is not False:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_EXECUTION_VIOLATION",
                "persisted NCAAF feature row must preserve can_execute=false",
            )

        event_id = _ncaaf_raw_event_id(feature.get("official_event_id"))
        if not event_id:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_EVENT_ID_MISSING",
                "persisted NCAAF feature row is missing official event identity",
            )
        fingerprint = _ncaaf_persisted_event_fingerprint(feature)
        prior_fingerprint = seen.get(event_id)
        if prior_fingerprint is not None:
            if prior_fingerprint == fingerprint:
                # The maintenance path can re-ingest the same immutable sporting
                # feature row with a later acquisition source_timestamp. This is
                # one event, not an additional training observation.
                continue
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_EVENT_DUPLICATE",
                f"conflicting persisted NCAAF feature rows for event {event_id}",
            )
        seen[event_id] = fingerprint

        game = games.get(event_id)
        if game is None:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_GAME_MISSING",
                f"settled NCAAF game is missing for persisted feature event {event_id}",
            )

        event_start = _dt(game["event_start_time"])
        persisted_start = _dt(feature.get("event_start_time"))
        if persisted_start != event_start:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_EVENT_TIME_MISMATCH",
                f"persisted feature kickoff does not match settled game for {event_id}",
            )
        feature_as_of = _dt(feature.get("feature_as_of"))
        if feature_as_of >= event_start:
            raise SpreadChallengerUnavailable(
                "SPREAD_FEATURE_LEAKAGE",
                f"persisted feature_as_of must precede event start: {event_id}",
            )

        raw_features = dict(feature.get("features") or {})
        features = _numeric_features(raw_features)
        if len(features) != len(raw_features):
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_FEATURES_MALFORMED",
                f"persisted NCAAF feature row contains non-numeric values: {event_id}",
            )

        persisted_manifest = dict(feature.get("source_manifest") or {})
        if str(persisted_manifest.get("feature_family_version") or "") != FEATURE_FAMILY_VERSION:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_FEATURE_FAMILY_MISMATCH",
                f"persisted NCAAF feature family is not {FEATURE_FAMILY_VERSION}: {event_id}",
            )
        try:
            home_prior_events = int(persisted_manifest["home_prior_events"])
            away_prior_events = int(persisted_manifest["away_prior_events"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SpreadChallengerUnavailable(
                "SPREAD_REPLAY_PERSISTED_NCAAF_PRIOR_AUDIT_MISSING",
                f"persisted NCAAF feature row lacks prior-event audit counts: {event_id}",
            ) from exc

        spread_manifest = {
            "program": MODEL_PROGRAM,
            "sport": "NCAAF",
            "feature_family_version": FEATURE_FAMILY_VERSION,
            "event_id": event_id,
            "feature_as_of": feature_as_of.isoformat(),
            "home_prior_events": home_prior_events,
            "away_prior_events": away_prior_events,
            "market_features_used": False,
            "moneyline_probability_used": False,
            "spread_line_used_as_feature": False,
            "manual_probability_adjustments": False,
            "source_manifest": dict(game.get("source_manifest") or {}),
        }
        out.append(MarginTrainingRow(
            event_id=event_id,
            event_start_time=event_start.isoformat(),
            feature_as_of=feature_as_of.isoformat(),
            margin=int(game["home_score"]) - int(game["away_score"]),
            features=features,
            source_manifest_sha256=_hash(spread_manifest),
        ))

    return sorted(out, key=lambda row: (_dt(row.event_start_time), row.event_id))


def _is_read_timeout(exc: Exception) -> bool:
    return type(exc).__name__ == "ReadTimeout"


def _execute_read_with_retry(build_query: Any, *, retries: int = 0) -> Any:
    attempt = 0
    while True:
        try:
            return build_query().execute()
        except Exception as exc:  # noqa: BLE001
            if not _is_read_timeout(exc) or attempt >= retries:
                raise
            attempt += 1
            sleep(NCAAF_PERSISTED_READ_TIMEOUT_BACKOFF_SECONDS * attempt)


def _paged_select(
    client: Any,
    table: str,
    fields: str,
    *,
    filters: Sequence[tuple[str, str, Any]] = (),
    order: str,
    read_timeout_retries: int = 0,
    page_size: int | None = None,
    keyset_column: str | None = None,
    identity_column: str | None = None,
) -> list[dict[str, Any]]:
    """Read bounded OFFSET pages or stable composite-keyset pages.

    For keyset reads, the event key is ordered first and the immutable row ID
    breaks ties. Only an empty response ends the scan: a server row cap can
    produce a short, nonempty page even when more rows are available.
    """
    if keyset_column is not None and (order != keyset_column or identity_column is None):
        raise ValueError("keyset paging requires the ordered cursor and a unique identity")

    rows: list[dict[str, Any]] = []
    page_size = max(1, int(PAGE_SIZE if page_size is None else page_size))
    offset = 0
    cursor: tuple[str, str] | None = None
    seen_identities: set[str] = set()
    while True:
        def build_query() -> Any:
            query = client.table(table).select(fields)
            for method, column, value in filters:
                query = getattr(query, method)(column, value)
            query = query.order(order)
            if keyset_column is None:
                return query.range(offset, offset + page_size - 1)
            query = query.order(identity_column)
            if cursor is not None:
                event, identity = cursor
                # Quote and escape raw PostgREST logic values. The leading
                # lower bound also lets the planner seek into the event index.
                event_term = json.dumps(event, ensure_ascii=False)
                identity_term = json.dumps(identity, ensure_ascii=False)
                query = query.gte(keyset_column, event).or_(
                    f"{keyset_column}.gt.{event_term},"
                    f"and({keyset_column}.eq.{event_term},{identity_column}.gt.{identity_term})"
                )
            return query.limit(page_size)

        response = _execute_read_with_retry(build_query, retries=read_timeout_retries)
        batch = list(response.data or [])
        if keyset_column is None:
            rows.extend(dict(row) for row in batch)
            if len(batch) < page_size:
                return rows
            offset += page_size
            continue
        if not batch:
            return rows
        for row in batch:
            event = row.get(keyset_column)
            if event is None:
                raise SpreadChallengerUnavailable(
                    "SPREAD_REPLAY_PAGE_CURSOR_MISSING",
                    f"{table} page is missing its {keyset_column} cursor value",
                )
            identity = row.get(identity_column)
            if identity is None:
                raise SpreadChallengerUnavailable(
                    "SPREAD_REPLAY_PAGE_IDENTITY_MISSING",
                    f"{table} page row is missing its {identity_column} identity",
                )
            key = str(identity)
            if key in seen_identities:
                raise SpreadChallengerUnavailable(
                    "SPREAD_REPLAY_PAGE_CURSOR_STALLED",
                    f"{table} keyset returned a previously read row",
                )
            seen_identities.add(key)
            cursor = (str(event), key)
            rows.append(dict(row))


def _load_ncaaf_game_rows(client: Any) -> list[dict[str, Any]]:
    return _paged_select(
        client,
        "wow_ncaaf_training_games",
        "training_game_id,official_event_id,season,event_start_time,home_team,away_team,home_points,away_points,result_source,result_source_timestamp,can_execute",
        order="event_start_time",
    )


def _load_ncaaf_persisted_game_rows(client: Any) -> list[dict[str, Any]]:
    """Load settled-game inputs with stable pagination for persisted shadow scoring."""
    return _paged_select(
        client,
        "wow_ncaaf_training_games",
        "training_game_id,official_event_id,season,event_start_time,home_team,away_team,home_points,away_points,result_source,result_source_timestamp,can_execute",
        order="official_event_id",
        read_timeout_retries=NCAAF_PERSISTED_READ_TIMEOUT_RETRIES,
        page_size=NCAAF_PERSISTED_PAGE_SIZE,
    )


def _load_ncaaf_persisted_feature_rows(client: Any) -> list[dict[str, Any]]:
    """Load immutable dynamic-team-state rows using a stable composite cursor.

    This ledger grows by re-ingest, not by settled games, so an OFFSET page deep
    into it exceeds Postgres' statement_timeout and the warm retry only re-reads
    the same cancelled page (SQLSTATE 57014). The read now advances by
    ``(official_event_id, training_row_id)`` so duplicate-event runs can span
    any number of fixed-size pages without losing or repeating rows.
    """
    return _paged_select(
        client,
        "wow_d1_training_rows",
        "training_row_id,official_event_id,event_start_time,feature_as_of,feature_schema_version,model_family,features,source_manifest,market_features_used,can_execute",
        filters=(
            ("eq", "sport", "NCAAF"),
            ("eq", "model_family", NCAAF_PERSISTED_FEATURE_MODEL_FAMILY),
            ("eq", "feature_schema_version", NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION),
        ),
        order="official_event_id",
        read_timeout_retries=NCAAF_PERSISTED_READ_TIMEOUT_RETRIES,
        page_size=NCAAF_PERSISTED_PAGE_SIZE,
        keyset_column="official_event_id",
        identity_column="training_row_id",
    )




def _ncaaf_feature_eligible_events(
    game_rows: Sequence[Mapping[str, Any]],
    *,
    min_prior_games: int = 5,
) -> dict[str, datetime]:
    """Lightweight exact inventory of settled events eligible for persisted features.

    Match the strictly-prior history threshold in build_dynamic_margin_rows
    without reconstructing thousands of expensive feature vectors.
    """
    events = sorted(
        _ncaaf_events_from_games(game_rows),
        key=lambda row: (_dt(row["event_start_time"]), str(row["event_id"])),
    )
    prior_counts: dict[str, int] = {}
    eligible: dict[str, datetime] = {}
    threshold = max(0, int(min_prior_games))
    for event in events:
        home = str(event.get("home_team") or "")
        away = str(event.get("away_team") or "")
        event_id = str(event["event_id"])
        kickoff = _dt(event["event_start_time"])
        if prior_counts.get(home, 0) >= threshold and prior_counts.get(away, 0) >= threshold:
            if event_id in eligible:
                raise SpreadChallengerUnavailable(
                    "SPREAD_REPLAY_PERSISTED_NCAAF_EVENT_DUPLICATE",
                    "settled NCAAF inventory contains duplicate eligible event identity",
                )
            eligible[event_id] = kickoff
        prior_counts[home] = prior_counts.get(home, 0) + 1
        prior_counts[away] = prior_counts.get(away, 0) + 1
    return eligible


def _latest_ncaaf_feature_eligible_event(
    game_rows: Sequence[Mapping[str, Any]],
    *,
    min_prior_games: int = 5,
) -> tuple[str, datetime] | None:
    """Return latest settled event with enough strictly prior games."""
    eligible = _ncaaf_feature_eligible_events(
        game_rows, min_prior_games=min_prior_games,
    )
    if not eligible:
        return None
    return max(eligible.items(), key=lambda item: (item[1], item[0]))


def _assert_ncaaf_persisted_feature_freshness(
    replay_rows: Sequence[MarginTrainingRow],
    game_rows: Sequence[Mapping[str, Any]],
    *,
    min_prior_games: int = 5,
) -> None:
    """Require full eligible-event coverage, not merely a matching latest row.

    Previously a missing *middle* eligible event could be silently excluded
    from challenger training while the newest row made freshness appear green.
    """
    expected = _ncaaf_feature_eligible_events(
        game_rows, min_prior_games=min_prior_games,
    )
    if not expected:
        return
    observed = {str(row.event_id): _dt(row.event_start_time) for row in replay_rows}
    if (
        len(observed) != len(replay_rows)
        or set(observed) != set(expected)
        or any(observed[event_id] != kickoff for event_id, kickoff in expected.items())
    ):
        raise SpreadChallengerUnavailable(
            "SPREAD_REPLAY_PERSISTED_NCAAF_FEATURES_STALE",
            "immutable NCAAF dynamic team-state rows do not exactly cover settled feature-eligible events",
        )


def load_ncaaf_persisted_replay_rows(client: Any) -> list[MarginTrainingRow]:
    """Load the immutable NCAAF team-state corpus for interactive spread scoring.

    This path intentionally has no expensive reconstruction fallback. If the
    governed immutable feature ledger is absent or inconsistent, the forward
    shadow fails closed with a spread-specific typed blocker instead of putting
    the shared web process back on the source-heavy reconstruction path.
    """
    features = _load_ncaaf_persisted_feature_rows(client)
    games = _load_ncaaf_persisted_game_rows(client)
    rows = adapt_ncaaf_persisted_rows(features, games)

    _assert_ncaaf_persisted_feature_freshness(rows, games)
    return rows


def load_replay_rows(client: Any, *, sport: str) -> list[MarginTrainingRow]:
    sport = str(sport).upper()
    if sport == "NFL":
        features = _paged_select(
            client, "wow_nfl_pregame_feature_rows",
            "game_id,gameday,feature_schema_version,max_prior_gameday,features,source_content_sha256s,row_inputs_hash,training_eligible",
            filters=(("eq", "training_eligible", True),), order="gameday",
        )
        games = _paged_select(
            client, "wow_nfl_training_games",
            "game_id,gameday,home_score,away_score,probability_publishable,can_execute",
            order="gameday",
        )
        return adapt_nfl_rows(features, games)
    if sport in ("NBA", "WNBA"):
        prefix = sport.lower()
        features = _paged_select(
            client, f"wow_{prefix}_pregame_feature_rows",
            "game_id,as_of,feature_schema_version,feature_payload,feature_payload_sha256",
            order="as_of",
        )
        games = _paged_select(
            client, f"wow_{prefix}_training_games",
            "game_id,game_date,home_score,away_score,settled",
            filters=(("eq", "settled", True),), order="game_date",
        )
        return adapt_basketball_rows(sport, features, games)
    if sport == "NCAAF":
        return adapt_ncaaf_rows(_load_ncaaf_game_rows(client))
    if sport == "NCAAB":
        raise SpreadChallengerUnavailable(
            "SPREAD_REPLAY_DATASET_UNAVAILABLE",
            "NCAAB governed training game/feature tables are not available for spread replay",
        )
    raise SpreadChallengerUnavailable("SPREAD_REPLAY_SPORT_UNSUPPORTED", f"unsupported replay sport: {sport}")


def run_historical_replay(*, sport: str, client: Any | None = None, min_rows: int = 300, ridge_alpha: float = 4.0) -> dict[str, Any]:
    db = client or _client()
    rows = load_replay_rows(db, sport=sport)
    artifact, metrics = train_margin_distribution_candidate(rows, sport=sport, min_rows=min_rows, ridge_alpha=ridge_alpha)
    receipt = research_receipt(artifact, metrics)
    receipt.update({
        "historical_replay": True,
        "historical_row_count": len(rows),
        "source_tables_read_only": True,
        "database_mutated": False,
        "production_registry_mutated": False,
        "can_execute": CAN_EXECUTE,
    })
    return {"artifact": artifact.payload(), "receipt": receipt}


__all__ = [
    "NCAAF_PERSISTED_FEATURE_MODEL_FAMILY",
    "NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION",
    "PAGE_SIZE",
    "SUPPORTED_REPLAY_SPORTS",
    "adapt_basketball_rows",
    "adapt_ncaaf_persisted_rows",
    "adapt_ncaaf_rows",
    "adapt_nfl_rows",
    "load_ncaaf_persisted_replay_rows",
    "load_replay_rows",
    "run_historical_replay",
]
