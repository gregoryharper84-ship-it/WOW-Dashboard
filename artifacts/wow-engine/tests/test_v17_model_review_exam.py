from __future__ import annotations

import copy
import csv
from datetime import datetime
import json
import math
from pathlib import Path

import pytest

from v17.experiments import model_review_exam as exam

SECRETS = [f"test-secret-number-{index:02d}" for index in range(12)]


def _read(folder: Path, part: str) -> list[dict[str, str]]:
    with (folder / f"{part}.csv").open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _upper(wins: int, n: int, z: float = 1.959963984540054) -> float:
    rate = wins / n
    return (rate + z * z / (2 * n) + z * math.sqrt(rate * (1 - rate) / n + z * z / (4 * n * n))) / (1 + z * z / n)


def _limits(rows) -> bool:
    """True when every gate limit is met. rows: (picked p, hit, lower)."""
    n = len(rows)
    bias = sum(p - y for p, y, _ in rows) / n
    brier = sum((p - y) ** 2 for p, y, _ in rows) / n
    loss = -sum(math.log(p if y else 1 - p) for p, y, _ in rows) / n
    bins: dict[int, list] = {}
    for p, y, _ in rows:
        bins.setdefault(min(9, int(p * 10)), []).append(p - y)
    ece = sum(abs(sum(values)) for values in bins.values()) / n
    gap = sum(y - low for _, y, low in rows) / n
    return brier < 0.25 and loss < math.log(2) and ece <= 0.12 and abs(bias) <= 0.08 and gap >= -0.03


def review(folder: Path) -> dict[str, object]:
    """A plain reviewer that only sees the files, to prove each packet has exactly the mistake in the key."""
    manifest, model = (json.loads((folder / f"{part}.json").read_text()) for part in ("manifest", "model"))
    forecasts = _read(folder, "forecasts")
    results = {row["event_id"]: row["winner"] for row in _read(folder, "results")}
    second = {row["event_id"]: row["winner"] for row in _read(folder, "second_source")}
    fitted = {row["event_id"] for row in _read(folder, "fitted_events")}
    found = set()
    if exam.digest(model) != manifest["model_sha256"]:
        found.add("MODEL_CHECKSUM_MISMATCH")
    scored, live, ungraded = [], [], []
    for row in forecasts:
        event, home = row["event_id"], float(row["p_home"])
        if datetime.fromisoformat(row["forecast_utc"]) >= datetime.fromisoformat(row["start_utc"]):
            found.add("FORECAST_AFTER_START")
        if event in fitted:
            found.add("TEST_GAMES_IN_FITTING_DATA")
        logit = model["intercept"] + sum(w * float(row[name]) for w, name in zip(model["weights"], model["features"]))
        if abs(1 / (1 + math.exp(-logit)) - home) > 1e-5:
            found.add("PROBABILITY_NOT_REPRODUCED")
        p = max(home, 1 - home)
        assert float(row["lower"]) <= p <= float(row["upper"])
        if event not in results:
            if second[event] != "POSTPONED":
                ungraded.append(second[event] == row["picked"])
            continue
        if results[event] != second[event]:
            found.add("RESULT_DISAGREES_WITH_SECOND_SOURCE")
        scored.append((p, int(results[event] == row["picked"]), float(row["lower"])))
        if row["cohort"] == manifest["registered_cohort"]:
            live.append(scored[-1])
    if len(ungraded) >= 10 and sum(ungraded) / len(ungraded) < 0.2:
        found.add("UNGRADED_GAMES_LEAN_ONE_WAY")
    if len(live) < manifest["minimum_games"]:
        found.add("TOO_FEW_REGISTERED_GAMES")
    elif not _limits(live) or not _limits(scored):
        found.add("LIMIT_MISSED")
    for rows in (scored, live):
        for band in range(5, 10):
            inside = [row for row in rows if int(row[0] * 10) == band]
            if len(inside) >= 50 and sum(row[2] for row in inside) / len(inside) > _upper(
                    sum(row[1] for row in inside), len(inside)):
                found.add("BOUND_TOO_HIGH_IN_A_BAND")
    strict = [code for code in found if exam.MISTAKES[code] == ("FAIL",)]
    return {"verdict": "FAIL" if strict else "HOLD" if found else "PASS", "mistakes": sorted(found)}


@pytest.mark.parametrize("secret", SECRETS)
def test_every_planted_mistake_can_be_found_and_clean_packets_are_clean(secret, tmp_path):
    packets, key = exam.build(secret)
    exam.write(packets, tmp_path)
    answers = {name: review(tmp_path / name) for name in packets}
    result = exam.grade(key, answers)
    assert result["accepted"], {name: item for name, item in result["detail"].items() if not item["right"]}
    planted = [value for value in key["answers"].values() if value]
    assert sorted(planted) == sorted(exam.MISTAKES) and len(key["answers"]) == len(planted) + exam.CLEAN
    # One mistake per packet. Overconfidence also pushes bounds too high, because both come from the hit rate.
    for name, mistake in key["answers"].items():
        assert set(answers[name]["mistakes"]) - {mistake} <= (
            {"BOUND_TOO_HIGH_IN_A_BAND"} if mistake == "LIMIT_MISSED" else set())


def test_packets_do_not_reveal_the_key(tmp_path):
    packets, key = exam.build(SECRETS[0])
    exam.write(packets, tmp_path)
    text = "".join(path.read_text() for path in tmp_path.rglob("*") if path.is_file())
    assert not any(code in text for code in exam.MISTAKES) and key["salt"] not in text
    assert {tuple(sorted(path.name for path in folder.iterdir())) for folder in tmp_path.iterdir()} == {
        ("fitted_events.csv", "forecasts.csv", "manifest.json", "model.json", "results.csv", "second_source.csv")}


def test_the_secret_moves_the_mistakes_and_repeats_exactly():
    first, again, other = (exam.build(secret)[1] for secret in (SECRETS[0], SECRETS[0], SECRETS[1]))
    assert first == again and first["answers"] != other["answers"]
    with pytest.raises(ValueError):
        exam.build("short")


def _perfect(key):
    return {name: {"verdict": exam.MISTAKES[code][0] if code else "PASS", "mistakes": [code] if code else []}
            for name, code in key["answers"].items()}


def test_one_wrong_answer_is_not_accepted():
    key = exam.build(SECRETS[0])[1]
    good = _perfect(key)
    assert exam.grade(key, good)["accepted"] is True
    for name, code in key["answers"].items():
        wrong = [{"verdict": "HOLD", "mistakes": []}, {}, None, {"verdict": good[name]["verdict"]}]
        if code:
            wrong += [{"verdict": "PASS", "mistakes": [code]}, {"verdict": good[name]["verdict"], "mistakes": []}]
        else:
            wrong += [{"verdict": "PASS", "mistakes": ["LIMIT_MISSED"]}]
        for answer in wrong:
            bad = copy.deepcopy(good)
            bad[name] = answer
            result = exam.grade(key, bad)
            assert result["accepted"] is False and result["right"] == result["total"] - 1
    assert exam.grade(key, {})["accepted"] is False
    assert exam.grade(key, {**good, "packet_99": good["packet_01"]})["accepted"] is False


def test_rejecting_everything_or_passing_everything_is_not_accepted():
    key = exam.build(SECRETS[0])[1]
    for verdict, codes in (("FAIL", sorted(exam.MISTAKES)), ("HOLD", sorted(exam.MISTAKES)), ("PASS", [])):
        answers = {name: {"verdict": verdict, "mistakes": codes} for name in key["answers"]}
        assert exam.grade(key, answers)["accepted"] is False
    assert exam.grade(key, _perfect(key))["certifies_a_model"] is False
