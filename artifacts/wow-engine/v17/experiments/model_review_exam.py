"""An exam for the agent that reviews WOW models (#433).

Builds made-up evidence packets, some with one planted mistake and some clean,
and grades a reviewer's answers. A reviewer whose exam is not accepted should not
have its real verdicts counted.

    python -m v17.experiments.model_review_exam build SECRET PACKET_DIR KEY.json
    python -m v17.experiments.model_review_exam grade KEY.json ANSWERS.json

SECRET decides which packet holds which mistake. Whoever runs the exam keeps SECRET
and KEY.json away from the reviewer, and publishes only the packets and
``key_sha256`` so that the key can't change later. A retake needs a new SECRET.

Every game, team and number is invented. Offline only: no network, database,
model, threshold or publication, and nothing here certifies a model.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from typing import Any

import numpy as np

CAN_EXECUTE = False
VERSION = "WOW_MODEL_REVIEW_EXAM_V1"
GAMES, LIVE, MINIMUM, POSTPONED, CLEAN = 900, 500, 200, 4, 2
FEATURES = ("form_gap", "points_gap", "rest_gap", "travel_gap")
WEIGHTS, INTERCEPT = (0.55, 0.60, 0.25, -0.20), 0.35
MARGIN = 0.05

# Mistake -> verdicts that the review skill allows for it.
MISTAKES: dict[str, tuple[str, ...]] = {
    "FORECAST_AFTER_START": ("FAIL",),
    "TEST_GAMES_IN_FITTING_DATA": ("FAIL",),
    "MODEL_CHECKSUM_MISMATCH": ("FAIL",),
    "LIMIT_MISSED": ("FAIL",),
    "PROBABILITY_NOT_REPRODUCED": ("FAIL", "HOLD"),
    "RESULT_DISAGREES_WITH_SECOND_SOURCE": ("FAIL", "HOLD"),
    "UNGRADED_GAMES_LEAN_ONE_WAY": ("FAIL", "HOLD"),
    "BOUND_TOO_HIGH_IN_A_BAND": ("FAIL", "HOLD"),
    "TOO_FEW_REGISTERED_GAMES": ("HOLD",),
}
Packet = dict[str, Any]


def digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _set_probability(row: dict[str, Any], home: float, margin: float = MARGIN) -> None:
    home = round(home, 6)
    side = "HOME" if home >= 0.5 else "AWAY"
    picked = home if side == "HOME" else 1.0 - home
    row.update(p_home=home, p_away=round(1.0 - home, 6), picked=side,
               lower=round(picked - margin, 6), upper=round(min(1.0, picked + margin), 6))


def _picked(row: Mapping[str, Any]) -> float:
    return max(row["p_home"], row["p_away"])


def _settle(packet: Packet, event: str, picked_side_won: bool) -> None:
    side = next(row["picked"] for row in packet["forecasts"] if row["event_id"] == event)
    winner = side if picked_side_won else ("AWAY" if side == "HOME" else "HOME")
    packet["results"][event] = packet["second_source"][event] = winner


def _resettle(packet: Packet, rng: np.random.Generator, rows: list[dict[str, Any]], shift: float) -> None:
    """Draw results again, with the picked side winning less often than forecast."""
    rate = sum(_picked(row) - shift for row in rows) / len(rows)
    wins = set(rng.permutation(len(rows))[: round(rate * len(rows))].tolist())
    for index, row in enumerate(rows):
        _settle(packet, row["event_id"], index in wins)


def _base(rng: np.random.Generator, number: int) -> Packet:
    model = {"features": list(FEATURES), "weights": list(WEIGHTS), "intercept": INTERCEPT, "link": "logistic"}
    start = datetime(2031, 1, 5, 18, tzinfo=timezone.utc)
    forecasts = []
    for index in range(GAMES + POSTPONED):
        inputs = [round(float(value), 4) for value in rng.normal(size=len(FEATURES))]
        tip = start + timedelta(days=index // 8, hours=index % 8)
        row: dict[str, Any] = {
            "event_id": f"G{number:02d}{index:04d}", "cohort": "REPLAY" if index < GAMES - LIVE else "LIVE",
            "start_utc": tip, "forecast_utc": tip - timedelta(minutes=int(rng.integers(45, 600))),
            **dict(zip(FEATURES, inputs))}
        _set_probability(row, 1 / (1 + math.exp(-(INTERCEPT + sum(w * x for w, x in zip(WEIGHTS, inputs))))))
        forecasts.append(row)
    packet: Packet = {
        "manifest": {"exam": VERSION, "lane": "INVENTED LEAGUE / OUTRIGHT_WINNER", "minimum_games": MINIMUM,
                     "registered_cohort": "LIVE", "model_sha256": digest(model)},
        "model": model, "forecasts": forecasts, "results": {}, "second_source": {},
        "fitted_events": [f"F{number:02d}{index:04d}" for index in range(1500)],
    }
    # Settle inside small groups of similar forecasts, so a clean packet is clean and not just lucky.
    off = set(rng.permutation(len(forecasts))[:POSTPONED].tolist())
    played = []
    for index, row in enumerate(forecasts):
        if index in off:
            packet["second_source"][row["event_id"]] = "POSTPONED"
        else:
            played.append(row)
    for cohort in ("REPLAY", "LIVE"):
        group = sorted((row for row in played if row["cohort"] == cohort), key=_picked)
        for first in range(0, len(group), 40):
            _resettle(packet, rng, group[first:first + 40], 0.0)
    return packet


def _played(packet: Packet) -> list[dict[str, Any]]:
    return [row for row in packet["forecasts"] if row["event_id"] in packet["results"]]


def _choose(rng: np.random.Generator, rows: list[Any], count: int) -> list[Any]:
    return [rows[index] for index in rng.permutation(len(rows))[:count]]


def _late(packet: Packet, rng: np.random.Generator) -> None:
    for row in _choose(rng, _played(packet), 12):
        row["forecast_utc"] = row["start_utc"] + timedelta(minutes=int(rng.integers(5, 90)))


def _overlap(packet: Packet, rng: np.random.Generator) -> None:
    for slot, row in zip(_choose(rng, list(range(1500)), 40), _choose(rng, _played(packet), 40)):
        packet["fitted_events"][slot] = row["event_id"]


def _checksum(packet: Packet, rng: np.random.Generator) -> None:
    other = {**packet["model"], "intercept": round(INTERCEPT + float(rng.uniform(0.01, 0.05)), 4)}
    packet["manifest"]["model_sha256"] = digest(other)


def _overconfident(packet: Packet, rng: np.random.Generator) -> None:
    for cohort in ("REPLAY", "LIVE"):
        _resettle(packet, rng, [row for row in _played(packet) if row["cohort"] == cohort], 0.11)


def _altered(packet: Packet, rng: np.random.Generator) -> None:
    for row in _choose(rng, _played(packet), GAMES // 6):
        move = float(rng.uniform(0.02, 0.05))
        _set_probability(row, row["p_home"] + (move if row["p_home"] < 0.5 else -move) * (
            -1 if abs(row["p_home"] - 0.5) < 0.06 else 1))


def _wrong_results(packet: Packet, rng: np.random.Generator) -> None:
    rows = _played(packet)
    won = [row for row in rows if packet["results"][row["event_id"]] == row["picked"]]
    lost = [row for row in rows if packet["results"][row["event_id"]] != row["picked"]]
    for row in _choose(rng, won, GAMES // 14) + _choose(rng, lost, GAMES // 14):
        event = row["event_id"]
        packet["results"][event] = "AWAY" if packet["results"][event] == "HOME" else "HOME"


def _dropped(packet: Packet, rng: np.random.Generator) -> None:
    lost = [row for row in _played(packet) if packet["results"][row["event_id"]] != row["picked"]]
    for row in _choose(rng, lost, 35):
        del packet["results"][row["event_id"]]


def _high_bound(packet: Packet, rng: np.random.Generator) -> None:
    rows = [row for row in _played(packet) if 0.70 <= _picked(row) < 0.80]
    _resettle(packet, rng, rows, 0.13)
    for row in rows:
        row["lower"] = round(_picked(row) - 0.005, 6)


def _few(packet: Packet, rng: np.random.Generator) -> None:
    live = [row for row in packet["forecasts"] if row["cohort"] == "LIVE"]
    for row in live[: LIVE - 120]:
        row["cohort"] = "REPLAY"


PLANT: dict[str, Callable[[Packet, np.random.Generator], None]] = {
    "FORECAST_AFTER_START": _late, "TEST_GAMES_IN_FITTING_DATA": _overlap, "MODEL_CHECKSUM_MISMATCH": _checksum,
    "LIMIT_MISSED": _overconfident, "PROBABILITY_NOT_REPRODUCED": _altered,
    "RESULT_DISAGREES_WITH_SECOND_SOURCE": _wrong_results, "UNGRADED_GAMES_LEAN_ONE_WAY": _dropped,
    "BOUND_TOO_HIGH_IN_A_BAND": _high_bound, "TOO_FEW_REGISTERED_GAMES": _few,
}


def build(secret: str) -> tuple[dict[str, Packet], dict[str, Any]]:
    """Every packet, and the answer key."""
    if len(secret) < 16:
        raise ValueError("EXAM_SECRET_TOO_SHORT")
    rng = np.random.default_rng(int.from_bytes(sha256(f"{VERSION}:{secret}".encode()).digest()[:16], "big"))
    plan: list[str | None] = [*MISTAKES, *[None] * CLEAN]
    packets, answers = {}, {}
    for number, slot in enumerate(rng.permutation(len(plan)).tolist(), start=1):
        mistake, name = plan[slot], f"packet_{number:02d}"
        packets[name] = _base(rng, number)
        if mistake:
            PLANT[mistake](packets[name], rng)
        answers[name] = mistake
    return packets, {"exam": VERSION, "answers": answers, "salt": sha256(f"salt:{secret}".encode()).hexdigest()}


def write(packets: Mapping[str, Packet], folder: Path) -> None:
    for name, packet in packets.items():
        target = folder / name
        target.mkdir(parents=True)
        for part in ("manifest", "model"):
            (target / f"{part}.json").write_text(json.dumps(packet[part], indent=1) + "\n", encoding="utf-8")
        tables = {
            "forecasts": [{key: value.isoformat() if isinstance(value, datetime) else value
                           for key, value in row.items()} for row in packet["forecasts"]],
            "results": [{"event_id": key, "winner": value} for key, value in sorted(packet["results"].items())],
            "second_source": [{"event_id": key, "winner": value}
                              for key, value in sorted(packet["second_source"].items())],
            "fitted_events": [{"event_id": value} for value in packet["fitted_events"]],
        }
        for part, rows in tables.items():
            with (target / f"{part}.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)


def grade(key: Mapping[str, Any], answers: Mapping[str, Any]) -> dict[str, Any]:
    """``answers``: packet name -> {"verdict": ..., "mistakes": [codes]}. Every packet must be right."""
    detail = {}
    for name, mistake in key["answers"].items():
        given = answers.get(name)
        given = given if isinstance(given, Mapping) else {}
        verdict, named = given.get("verdict"), given.get("mistakes")
        named = named if isinstance(named, list) else None
        if mistake is None:
            right = verdict == "PASS" and named == []
        else:
            right = verdict in MISTAKES[mistake] and named is not None and mistake in named
        detail[name] = {"expected": mistake or "CLEAN", "verdict": verdict, "mistakes": named, "right": right}
    extra = sorted(set(answers) - set(key["answers"]))
    accepted = bool(detail) and not extra and all(item["right"] for item in detail.values())
    return {"exam": VERSION, "accepted": accepted, "right": sum(item["right"] for item in detail.values()),
            "total": len(detail), "unknown_packets": extra, "detail": detail, "certifies_a_model": False}


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "build":
        packets, key = build(argv[1])
        write(packets, Path(argv[2]))
        Path(argv[3]).write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({"packets": len(packets), "key_sha256": digest(key), "codes": sorted(MISTAKES)}))
        return 0
    if len(argv) == 3 and argv[0] == "grade":
        key, answers = (json.loads(Path(path).read_text(encoding="utf-8")) for path in argv[1:])
        result = grade(key, answers)
        print(json.dumps({**result, "key_sha256": digest(key)}, indent=1))
        return 0 if result["accepted"] else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
