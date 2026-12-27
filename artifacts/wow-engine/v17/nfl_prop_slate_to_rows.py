#!/usr/bin/env python3
"""Convert a canonical lines-format NFL slate into the probe's rows-only JSON.

Usage
-----
    python3 v17/nfl_prop_slate_to_rows.py --slate slate.json --out rows.json
    python3 v17/nfl_prop_slate_to_rows.py --slate slate.json --events events.json --out rows.json
    python3 v17/nfl_prop_slate_to_rows.py --self-test

Input slate
-----------
JSON with ``can_execute: false`` and a non-empty ``lines`` list. Each line
needs ``row_key``, ``player``, ``stat_type``, ``line`` and
``available_directions`` (``MORE`` and/or ``LESS``).

Event identity
--------------
A probe row needs a timezone-aware kickoff. Event IDs are optional. The converter looks
for them in this order:

1. On the line itself: ``event_id`` (or ``provider_event_id``) and
   ``event_start_time`` (or ``scheduled_start_utc``).
2. In an events list: the slate's own ``events`` key, or ``--events FILE``
   holding a list (or ``{"events": [...]}``). Each event may supply
   ``provider_event_id`` (or ``official_event_id`` / ``canonical_event_id``),
   ``home_team``, ``away_team`` and ``scheduled_start_utc``. A line without an
   event id is matched to exactly one event by ``team`` and ``opponent``.

Team values are compared only after removing case and punctuation
(``"Chi"`` equals ``"CHI"``); there are no built-in aliases. If the events
list uses a different form (for example full names where the lines use
codes), put ``event_id`` and ``event_start_time`` on each line instead.
A missing event, an ambiguous team match, or a duplicate event id stops the
conversion. No match is guessed and no network request is made. Every row
carries ``sport: "NFL"`` and only fields accepted by the governed
``PickRequestRow`` model. The finished file is validated with the probe's
``load_rows()`` and only then moved into place.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staged_nfl_prop_replay import TypedExit, load_rows  # noqa: E402

MINIMAL_DIRECTIONS = frozenset({"MORE", "LESS"})
EVENT_ID_KEYS = ("provider_event_id", "official_event_id", "canonical_event_id")
EVENT_TIME_KEYS = ("scheduled_start_utc", "event_start_time")


def team_token(value: Any) -> str:
    """Fold a team label to uppercase letters and digits; no alias mapping."""
    return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())


def _first_text(source: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = source.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def _read_json(path_text: str, *, what: str) -> Any:
    path = Path(path_text)
    if not path.is_file():
        raise TypedExit("SLATE_FILE_MISSING", f"{what} not found: {path_text}", 3)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TypedExit("SLATE_FILE_INVALID", f"{path_text}: {exc}", 3) from exc


def load_events(slate: dict[str, Any], events_file: str) -> list[dict[str, Any]]:
    raw: Any = _read_json(events_file, what="events file") if events_file else slate.get("events")
    if isinstance(raw, dict):
        raw = raw.get("events")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TypedExit("SLATE_FILE_INVALID", "events must be a list of event objects", 3)
    for index, event in enumerate(raw):
        if not isinstance(event, dict):
            raise TypedExit("SLATE_FILE_INVALID", f"events[{index}] must be an object", 3)
    return raw


def index_events(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    events_by_id: dict[str, dict[str, Any]] = {}
    for event in events:
        for key in EVENT_ID_KEYS:
            value = _first_text(event, (key,))
            if not value:
                continue
            if value in events_by_id and events_by_id[value] is not event:
                raise TypedExit("EVENT_AMBIGUOUS", f"duplicate event id {value} in events", 3)
            events_by_id[value] = event
    return events_by_id


def resolve_event(
    line: dict[str, Any],
    *,
    where: str,
    events: list[dict[str, Any]],
    events_by_id: dict[str, dict[str, Any]],
) -> tuple[str, str]:
    line_id = _first_text(line, ("event_id", "provider_event_id"))
    line_time = _first_text(line, ("event_start_time", "scheduled_start_utc"))
    event = events_by_id.get(line_id) if line_id else None

    if event is None and events:
        team, opponent = team_token(line.get("team")), team_token(line.get("opponent"))
        matches = [
            item
            for item in events
            if team
            and opponent
            and (
                (team_token(item.get("home_team")) == team and team_token(item.get("away_team")) == opponent)
                or (team_token(item.get("away_team")) == team and team_token(item.get("home_team")) == opponent)
            )
        ]
        if len(matches) > 1:
            raise TypedExit(
                "EVENT_AMBIGUOUS",
                f"{where}: {len(matches)} events match {line.get('team')} vs {line.get('opponent')}; "
                "pass a per-line event_id",
                3,
            )
        if not matches and not line_time:
            raise TypedExit(
                "EVENT_UNRESOLVED",
                f"{where}: no event matches {line.get('team')} vs {line.get('opponent')} "
                "(team values must match events after case/punctuation folding)",
                3,
            )
        if matches:
            event = matches[0]

    event_id = line_id or (_first_text(event, EVENT_ID_KEYS) if event else "")
    start_time = line_time or (_first_text(event, EVENT_TIME_KEYS) if event else "")
    # Provider IDs are optional: the authenticated V17 identity resolver can
    # bind player + exact kickoff + opponent to canonical identity. Never treat
    # a PropsMadness game identifier as a canonical event ID.
    if not start_time:
        raise TypedExit(
            "EVENT_START_TIME_MISSING",
            f"{where}: no event_start_time/scheduled_start_utc on the line or event",
            3,
        )
    times = set()
    for source in (line, event or {}):
        for key in EVENT_TIME_KEYS:
            value = _first_text(source, (key,))
            if not value:
                continue
            try:
                kickoff = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise TypedExit("EVENT_START_TIME_INVALID", f"{where}: invalid kickoff", 3) from exc
            if kickoff.utcoffset() is None:
                raise TypedExit("EVENT_START_TIME_INVALID", f"{where}: timezone required", 3)
            times.add(kickoff)
    if len(times) != 1:
        raise TypedExit("EVENT_START_TIME_CONFLICT", f"{where}: conflicting kickoffs", 3)
    parsed_start = times.pop()
    return event_id, parsed_start.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def build_rows(document: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events_by_id = index_events(events)
    rows: list[dict[str, Any]] = []
    for index, line in enumerate(document["lines"]):
        where = f"lines[{index}]"
        base_key = str(line.get("row_key") or "").strip()
        if not base_key:
            raise TypedExit("ROW_KEY_MISSING", f"{where}: row_key is required", 3)
        if "-" in base_key and base_key.rsplit("-", 1)[-1] in MINIMAL_DIRECTIONS:
            raise TypedExit(
                "ROW_KEY_INVALID",
                f"{where}: row_key {base_key} must be the line key, without a direction suffix",
                3,
            )
        player = str(line.get("player") or "").strip()
        stat_type = str(line.get("stat_type") or "").strip()
        if not player or not stat_type:
            raise TypedExit("LINE_INVALID", f"{where}: player and stat_type are required", 3)
        raw_line = line.get("line")
        if isinstance(raw_line, bool) or raw_line is None:
            raise TypedExit("LINE_INVALID", f"{where}: line must be a number", 3)
        try:
            line_value = float(raw_line)
        except (TypeError, ValueError) as exc:
            raise TypedExit("LINE_INVALID", f"{where}: line must be a number", 3) from exc
        if not math.isfinite(line_value):
            raise TypedExit("LINE_INVALID", f"{where}: line must be finite", 3)
        directions = [str(value).strip().upper() for value in (line.get("available_directions") or [])]
        if not directions or any(direction not in MINIMAL_DIRECTIONS for direction in directions):
            raise TypedExit(
                "DIRECTION_SET_INVALID",
                f"{where}: available_directions must be a non-empty subset of MORE, LESS",
                3,
            )
        event_id, start_time = resolve_event(
            line, where=where, events=events, events_by_id=events_by_id
        )
        for direction in directions:
            rows.append(
                {
                    "row_key": f"{base_key}-{direction}",
                    "event_id": event_id,
                    "event_start_time": start_time,
                    "sport": "NFL",
                    "player": player,
                    "stat_type": stat_type,
                    "line": line_value,
                    "direction": direction,
                    "opponent": line.get("opponent"),
                }
            )
    return rows


def convert(slate_path: str, out_path: str, events_file: str = "") -> dict[str, Any]:
    document = _read_json(slate_path, what="slate file")
    if not isinstance(document, dict):
        raise TypedExit("SLATE_FILE_INVALID", "slate file must be a JSON object", 3)
    if document.get("can_execute") is not False:
        raise TypedExit("SLATE_FILE_INVALID", "slate can_execute must be explicitly false", 3)
    lines = document.get("lines")
    if not isinstance(lines, list) or not lines:
        raise TypedExit("SLATE_FILE_INVALID", "slate lines must be a non-empty list", 3)
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            raise TypedExit("SLATE_FILE_INVALID", f"lines[{index}] must be an object", 3)

    events = load_events(document, events_file)
    rows = build_rows(document, events)
    rows_document: dict[str, Any] = {"can_execute": False, "rows": rows}
    request_id = str(document.get("request_id") or "").strip()
    if request_id:
        rows_document["request_id"] = request_id

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(out.name + ".tmp")
    try:
        temp.write_text(json.dumps(rows_document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        # Validate with the probe's own loader before the output exists.
        load_rows(str(temp))
        os.replace(temp, out)
    finally:
        if temp.exists():
            temp.unlink()
    return {"status": "CONVERTED", "lines": len(lines), "rows": len(rows), "out": str(out)}


def self_test() -> int:
    failures: list[str] = []
    total = 0

    def check(condition: bool, label: str) -> None:
        nonlocal total
        total += 1
        if not condition:
            failures.append(label)

    base = {
        "row_key": "P-01",
        "player": "Test Player",
        "team": "CHI",
        "opponent": "SEA",
        "stat_type": "PASSING_YARDS",
        "line": 250.5,
        "available_directions": ["MORE", "LESS"],
    }
    slate = {
        "request_id": "selftest",
        "can_execute": False,
        "lines": [
            base,
            {
                **base,
                "row_key": "P-02",
                "player": "Other Player",
                "stat_type": "RECEIVING_YARDS",
                "line": 65.5,
                "available_directions": ["MORE"],
            },
        ],
    }
    event = {
        "provider_event_id": "401999001",
        "home_team": "chi",
        "away_team": "Sea",
        "scheduled_start_utc": "2026-12-27T18:00:00Z",
    }

    with tempfile.TemporaryDirectory(prefix="wow-slate-to-rows-") as work:
        root = Path(work)

        def write(name: str, payload: Any) -> str:
            path = root / name
            path.write_text(json.dumps(payload), encoding="utf-8")
            return str(path)

        slate_path = write("slate.json", slate)
        embedded_path = write("slate_embedded.json", {**slate, "events": [event]})
        events_path = write("events.json", {"events": [event]})

        out = root / "rows.json"
        result = convert(embedded_path, str(out))
        written = json.loads(out.read_text(encoding="utf-8"))
        rows = written.get("rows", [])
        check(
            result["status"] == "CONVERTED" and result["rows"] == 3 and len(rows) == 3,
            "conversion expands 2 lines into 3 rows",
        )
        check(
            [row.get("row_key") for row in rows] == ["P-01-MORE", "P-01-LESS", "P-02-MORE"],
            "conversion emits line-direction row keys",
        )
        check(
            all(
                row.get("event_id") == "401999001"
                and row.get("event_start_time") == "2026-12-27T18:00:00Z"
                for row in rows
            ),
            "conversion fills event identity from the matching event",
        )
        check(
            written.get("can_execute") is False and written.get("request_id") == "selftest",
            "rows document stays can_execute false and keeps request_id",
        )
        check(
            all(row.get("sport") == "NFL" for row in rows),
            "conversion emits sport NFL on every row",
        )

        out_events = root / "rows_from_events.json"
        result_events = convert(slate_path, str(out_events), events_path)
        check(
            result_events["rows"] == 3 and out_events.is_file(),
            "separate --events file converts the same slate",
        )

        schedule_only = {
            **slate,
            "lines": [{**base, "row_key": "P-SCHEDULE", "event_start_time": "2026-12-27T18:00:00Z"}],
            "events": [{"home_team": "CHI", "away_team": "SEA", "scheduled_start_utc": "2026-12-27T18:00:00Z"}],
        }
        schedule_path = write("schedule_only.json", schedule_only)
        schedule_out = root / "rows_schedule_only.json"
        schedule_result = convert(schedule_path, str(schedule_out))
        schedule_rows = json.loads(schedule_out.read_text(encoding="utf-8"))["rows"]
        check(
            schedule_result["rows"] == 2 and all(row["event_id"] == "" and row["event_start_time"] == "2026-12-27T18:00:00Z" for row in schedule_rows),
            "schedule-only event identity defers provider binding to authenticated resolver",
        )

        for supplied in ("", "401999001"):
            try:
                resolve_event(
                    {**base, "event_id": supplied, "event_start_time": "2026-12-27T19:00:00Z"},
                    where="test", events=[event], events_by_id=index_events([event]),
                )
                check(False, "reject conflicting kickoff")
            except TypedExit as exc:
                check(exc.code == "EVENT_START_TIME_CONFLICT", "line and schedule must agree")

        direct_path = write(
            "slate_direct.json",
            {
                **slate,
                "lines": [
                    {
                        **base,
                        "event_id": "2026_17_CHI_SEA",
                        "event_start_time": "2026-12-27T18:00:00Z",
                    }
                ],
            },
        )
        out_direct = root / "rows_direct.json"
        result_direct = convert(direct_path, str(out_direct))
        direct_rows = json.loads(out_direct.read_text(encoding="utf-8")).get("rows", [])
        check(
            result_direct["rows"] == 2 and out_direct.is_file(),
            "direct per-line event fields convert without an events list",
        )
        check(
            [
                (row.get("row_key"), row.get("event_id"), row.get("event_start_time"))
                for row in direct_rows
            ]
            == [
                ("P-01-MORE", "2026_17_CHI_SEA", "2026-12-27T18:00:00Z"),
                ("P-01-LESS", "2026_17_CHI_SEA", "2026-12-27T18:00:00Z"),
            ],
            "direct per-line fields fill event identity on both directions",
        )

        def expect_stop(label: str, code: str, events_payload: Any = None) -> None:
            events_arg = "" if events_payload is None else write(f"events_{label}.json", events_payload)
            target = root / f"fail_{label}.json"
            try:
                convert(slate_path, str(target), events_arg)
                check(False, f"{label} must stop with {code}")
            except TypedExit as exc:
                leftover = list(root.glob(f"fail_{label}*"))
                check(
                    exc.code == code and exc.exit_code == 3 and not leftover,
                    f"{label} stops {code} with exit 3 and no output",
                )

        expect_stop("missing_start", "EVENT_START_TIME_MISSING")
        expect_stop(
            "timezone_missing",
            "EVENT_START_TIME_MISSING",
            {
                "events": [
                    {key: value for key, value in event.items() if key != "scheduled_start_utc"}
                ]
            },
        )
        expect_stop(
            "unresolved",
            "EVENT_UNRESOLVED",
            {"events": [{**event, "home_team": "Chicago Bears", "away_team": "Seattle Seahawks"}]},
        )
        expect_stop(
            "ambiguous",
            "EVENT_AMBIGUOUS",
            {"events": [event, {**event, "provider_event_id": "401999009"}]},
        )
        expect_stop(
            "duplicate",
            "EVENT_AMBIGUOUS",
            {
                "events": [
                    event,
                    {
                        **event,
                        "home_team": "BUF",
                        "away_team": "MIA",
                        "scheduled_start_utc": "2026-12-27T21:00:00Z",
                    },
                ]
            },
        )

    if failures:
        print("SELF_TEST_FAILED " + json.dumps(failures))
        return 1
    print(f"SELF_TEST_PASS checks={total} no_network=true")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--slate", default="", help="canonical lines-format NFL slate JSON")
    parser.add_argument("--out", default="", help="rows-only rows.json to write after load_rows passes")
    parser.add_argument("--events", default="", help="optional saved events JSON (list or {events: [...]})")
    parser.add_argument("--self-test", action="store_true", help="offline conversion and fail-closed checks; no network, no files kept")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.slate or not args.out:
        parser.error("--slate and --out are required unless --self-test is given")
    try:
        result = convert(args.slate, args.out, args.events)
    except TypedExit as exc:
        print("CONVERT_STOP " + json.dumps({"code": exc.code, "detail": exc.detail}, sort_keys=True))
        return exc.exit_code
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
