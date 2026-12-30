"""Prospective receiving-yards test (#1939): freeze and grading rules, on synthetic games."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ENGINE = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE / "scripts"))

import nfl_recyds_prospective_test as P  # noqa: E402

Z = P.Z
NOW = datetime(2026, 12, 25, 1, tzinfo=timezone.utc)
SUNDAY = datetime(2026, 12, 27, 18, tzinfo=timezone.utc)


def _sources():
    done = [(w, f"2026_{w:02d}_A_B") for w in range(1, 12)]
    stats = pd.DataFrame([{"player_id": pid, "team": t, "game_id": g, "season": 2026, "week": w, "event_index": 202600 + w,
                           "receiving_yards": 10.0 * w, "targets": 5.0} for w, g in done for pid, t in (("P1", "A"), ("P2", "B"))])
    schedule = pd.DataFrame(
        [{"game_id": g, "week": w, "home_team": "B", "away_team": "A", "kickoff": SUNDAY - timedelta(weeks=16 - w), "home_score": 20.0}
         for w, g in done]
        + [{"game_id": "2026_16_A_B", "week": 16, "home_team": "B", "away_team": "A", "kickoff": SUNDAY, "home_score": np.nan},
           {"game_id": "2026_16_C_D", "week": 16, "home_team": "D", "away_team": "C", "kickoff": NOW + timedelta(hours=17), "home_score": np.nan}])
    roster = pd.DataFrame([{"gsis_id": p, "full_name": p, "team": t, "status": "ACT", "week": 16}
                           for p, t in (("P1", "A"), ("P2", "B"), ("NEW", "A"), ("P3", "C"))])
    return stats, schedule, roster


def test_universe_uses_only_open_games_and_strictly_earlier_history():
    rows, audit = P.eligible_rows(*_sources(), 16, NOW)
    assert audit["games"] == ["2026_16_A_B"]  # the other game starts before the test window
    assert list(rows.player_id) == ["P1", "P2"] and audit["players_with_fewer_than_ten_prior_games"] == 1
    assert rows.history_last_event_index.max() == 202611 < 202616
    assert [y for y, _ in rows.pairs[0]] == [10.0 * w for w in range(2, 12)]


@pytest.mark.parametrize("change,message", [
    (lambda st, sc, ro: (st, sc, ro, SUNDAY), "still open"),
    (lambda st, sc, ro: (pd.concat([st, st.tail(1).assign(event_index=202616)]), sc, ro, NOW), "already contain this week"),
    (lambda st, sc, ro: (st[~(st.week.eq(11) & st.team.eq("B"))], sc, ro, NOW), "without complete official stats"),
])
def test_freeze_refuses_late_leaky_or_incomplete_inputs(change, message):
    stats, schedule, roster, now = change(*_sources())
    with pytest.raises(SystemExit, match=message):
        P.eligible_rows(stats, schedule, roster, 16, now)


def _frozen(**over):
    return pd.DataFrame([{"player_id": p, "game_id": "2026_16_A_B", "line": 30.5, "status": "IN_TEST",
                          "created_at": "2026-12-25T01:00:00Z", **over} for p in ("P1", "P2", "P9")])


def _final(home_score=24.0, teams=("A", "B")):
    _, schedule, _ = _sources()
    schedule.loc[schedule.game_id.eq("2026_16_A_B"), "home_score"] = home_score
    stats = pd.DataFrame([{"player_id": f"X{t}" if t != "A" else "P1", "team": t, "game_id": "2026_16_A_B", "season": 2026,
                           "receiving_yards": 44.0} for t in teams])
    snaps = pd.DataFrame([{"gsis_id": p, "team": t, "game_id": "2026_16_A_B", "offense_snaps": n}
                          for p, t, n in (("P1", "A", 40), ("P2", "B", 12), ("P9", "B", 0))])
    return stats, snaps, schedule


def test_grading_counts_zero_target_games_and_voids_players_who_did_not_play():
    got = P.attach_outcomes(_frozen(), *_final())
    assert list(got.basis) == ["OFFICIAL_STAT_ROW", "PLAYED_WITHOUT_STAT_ROW", "NO_OFFENSIVE_SNAP"]
    assert list(got.y[:2]) == [1, 0] and pd.isna(got.y[2])


def test_nothing_is_graded_from_a_game_that_is_not_final_or_was_frozen_late():
    assert set(P.attach_outcomes(_frozen(), *_final(home_score=np.nan)).basis) == {"OFFICIAL_STAT_SOURCE_NOT_FINAL"}
    assert set(P.attach_outcomes(_frozen(), *_final(teams=("A",))).basis) == {"OFFICIAL_STAT_SOURCE_NOT_FINAL"}
    assert set(P.attach_outcomes(_frozen(created_at="2026-12-27T18:00:00Z"), *_final()).basis) == {"FROZEN_AFTER_KICKOFF"}


def _graded(n, challenger, incumbent, hit, status="IN_TEST", bound=0.8):
    return pd.DataFrame([{"player_id": f"p{i}", "game_id": f"g{i % 40}", "grade": "GRADED", "basis": "OFFICIAL_STAT_ROW",
                          "status": status, "y": int(i % 100 < hit), "challenger": {"probability_more": challenger, "more_lower_bound": bound},
                          "incumbent": {"probability_more": incumbent, "more_lower_bound": bound}} for i in range(n)])


def test_decision_needs_the_sample_and_can_fail():
    assert P.decide(_graded(399, 0.4, 0.6, 40))["primary"]["verdict"] == "INSUFFICIENT_SAMPLE"
    assert P.decide(_graded(400, 0.4, 0.6, 40))["primary"]["verdict"] == "PASS"
    assert P.decide(_graded(400, 0.6, 0.4, 40))["primary"]["verdict"] == "FAIL"
    held = P.decide(_graded(400, 0.4, 0.6, 40, status="OUT_OF_DISTRIBUTION_HOLD"))
    assert held["primary"]["verdict"] == "INSUFFICIENT_SAMPLE" and held["out_of_distribution_held"] == 400


def test_high_more_stays_on_hold_until_one_hundred_picks_and_can_fail():
    assert P.decide(_graded(99, 0.92, 0.95, 95))["high_confidence_more"]["verdict"] == "HOLD_INSUFFICIENT_SAMPLE"
    assert P.decide(_graded(200, 0.92, 0.95, 95))["high_confidence_more"]["verdict"] == "PASS"
    assert P.decide(_graded(200, 0.92, 0.95, 82))["high_confidence_more"]["verdict"] == "FAIL"


MANIFEST = P.load_manifest()
FILES = sorted(P.FREEZE_DIR.glob("2026_*.json"))


def test_manifest_requires_weeks_16_to_18_and_matches_every_committed_freeze():
    weeks = MANIFEST["weeks"]
    assert {w: len(v["games"]) for w, v in weeks.items()} == {"16": 11, "17": 16, "18": 16}
    frozen = {f"2026_{w}.json" for w, v in weeks.items() if v["file_sha256"]}
    assert "2026_16.json" in frozen and frozen == {p.name for p in FILES}
    for p in FILES:
        week = weeks[p.stem[-2:]]
        assert Z._sha(p) == week["file_sha256"] and week["receipt_comment_id"]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_committed_freeze_is_intact_pregame_and_research_only(path):
    record = json.loads(path.read_text())
    assert record["can_execute"] is record["probability_publishable"] is record["written_to_production"] is False
    assert record["model_artifact_checksum"] == Z.B.ARTIFACT_CHECKSUM
    assert record["prospective_test"] == Z.PROSPECTIVE_TEST and P.rows_digest(record["rows"]) == record["rows_sha256"]
    start = Z.PROSPECTIVE_TEST["kickoff_at_or_after"]
    week = int(record["week"][-2:])
    assert {r["game_id"] for r in record["rows"]} == set(MANIFEST["weeks"][str(week)]["games"])
    for r in record["rows"]:
        assert record["created_at"] < r["kickoff_utc"] >= start
        assert r["history_last_event_index"] < 202600 + week
        assert r["threshold_kind"] == "INTERNAL_PLAYER_MEDIAN"
        for name in P.PINNED:
            assert r[name]["more_lower_bound"] <= r[name]["probability_more"] <= 1 - r[name]["less_lower_bound"]


def test_the_real_test_cannot_be_graded_while_a_required_week_is_missing():
    assert P.REQUIRED_WEEKS == ("16", "17", "18")
    if len(FILES) == 3:
        pytest.skip("all weeks are frozen")
    with pytest.raises(SystemExit, match="exactly the weeks"):
        P.load_freezes(pd.DataFrame(), fetch=lambda _: pytest.fail("no receipt should be read"))


def _complete(tmp_path):
    """The committed week 16 as a one-week test that is complete, with a fake GitHub."""
    record = json.loads(FILES[0].read_text())
    manifest = {"weeks": {"16": dict(MANIFEST["weeks"]["16"])}}
    kick = {r["game_id"]: P._utc(r["kickoff_utc"]) for r in record["rows"]}
    schedule = pd.DataFrame([{"game_id": g, "week": 16, "away_team": a, "home_team": h, "kickoff": kick[g]}
                             for g, (a, h) in manifest["weeks"]["16"]["games"].items()])
    comment = {"id": manifest["weeks"]["16"]["receipt_comment_id"], "user": {"login": P.RECEIPT_AUTHOR},
               "issue_url": f"https://api.github.com/repos/{P.REPOSITORY}/issues/{P.RECEIPT_ISSUE}",
               "created_at": "2026-12-25T00:51:06Z", "updated_at": "2026-12-25T00:51:06Z"}

    def write(rehash=True):
        path = tmp_path / FILES[0].name
        record["rows_sha256"], record["row_count"] = P.rows_digest(record["rows"]), len(record["rows"])
        path.write_text(json.dumps(record, sort_keys=True, indent=1) + "\n")
        if rehash:
            manifest["weeks"]["16"]["file_sha256"] = Z._sha(path)
        (tmp_path / P.MANIFEST_NAME).write_text(json.dumps(manifest))
        comment["body"] = f"sha256 {manifest['weeks']['16']['file_sha256']}"
        return comment, schedule
    return record, write


def _load(tmp_path, comment, schedule):
    return P.load_freezes(schedule, tmp_path, fetch=lambda _: comment, required=("16",))


def test_complete_published_freeze_loads(tmp_path):
    record, write = _complete(tmp_path)
    assert len(_load(tmp_path, *write(rehash=False))) == record["row_count"] == 293  # the committed file, byte for byte


def _drop_game(record):
    record["rows"] = [r for r in record["rows"] if r["game_id"] != "2026_16_ARI_NO"]


@pytest.mark.parametrize("edit,rehash,message", [
    (lambda r: r["rows"].pop(), False, "manifest sha256"),
    (_drop_game, True, "required games"),
    (lambda r: r.update(model_artifact_checksum="x"), True, "model changed"),
    (lambda r: r["rows"][0].update(team="GB"), True, "official schedule"),
])
def test_changed_or_partial_freeze_is_refused_even_when_rehashed(tmp_path, edit, rehash, message):
    record, write = _complete(tmp_path)
    edit(record)
    with pytest.raises(SystemExit, match=message):
        _load(tmp_path, *write(rehash))


ISSUE = "https://api.github.com/repos/{}/issues/{}"


@pytest.mark.parametrize("change,message", [
    ({"id": 1}, "expected comment"),
    ({"user": {"login": "someone-else"}}, "expected comment"),
    ({"issue_url": ISSUE.format("other/repo", P.RECEIPT_ISSUE)}, "expected comment"),
    ({"issue_url": ISSUE.format(P.REPOSITORY, 1)}, "expected comment"),
    ({"user": None}, "missing a required field"),
    ({"body": "no digest"}, "does not publish"),
    ({"updated_at": "2026-12-28T00:00:00Z"}, "edited"),
    ({"created_at": "2026-12-27T18:30:00Z", "updated_at": "2026-12-27T18:30:00Z"}, "published after"),
])
def test_github_receipt_must_be_genuine_unedited_and_before_kickoff(tmp_path, change, message):
    _, write = _complete(tmp_path)
    comment, schedule = write(rehash=False)
    with pytest.raises(SystemExit, match=message):
        _load(tmp_path, {**comment, **change}, schedule)


@pytest.mark.parametrize("status", ["HTTP 403", "HTTP 404", "HTTP 429"])
def test_receipts_come_from_github_and_an_api_failure_stops_grading(tmp_path, monkeypatch, status):
    _, write = _complete(tmp_path)
    comment, schedule = write(rehash=False)
    calls = []

    def run(command, **_):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps(comment), stderr="")
    monkeypatch.setattr(P.subprocess, "run", run)
    assert len(P.load_freezes(schedule, tmp_path, required=("16",))) == 293
    assert calls == [["gh", "api", f"repos/{P.REPOSITORY}/issues/comments/{comment['id']}"]]
    monkeypatch.setattr(P.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=1, stdout=json.dumps(comment), stderr=status))
    with pytest.raises(SystemExit, match="did not return"):
        P.load_freezes(schedule, tmp_path, required=("16",))


def test_a_game_moved_before_publication_is_refused(tmp_path):
    _, write = _complete(tmp_path)
    comment, schedule = write(rehash=False)
    comment = {**comment, "created_at": "2026-12-27T12:00:00Z", "updated_at": "2026-12-27T12:00:00Z"}
    with pytest.raises(SystemExit, match="published after"):
        _load(tmp_path, comment, schedule)  # WAS@MIN started at 01:00Z


def test_inventory_must_match_the_required_weeks_and_the_official_schedule():
    weeks = {w: {"games": {f"g{w}": ["A", "B"]}, "receipt_comment_id": int(w)} for w in P.REQUIRED_WEEKS}
    schedule = pd.DataFrame([{"game_id": f"g{w}", "week": int(w), "kickoff": SUNDAY} for w in P.REQUIRED_WEEKS])
    P.require_inventory(weeks, schedule)
    with pytest.raises(SystemExit, match="required weeks"):  # a week removed from the manifest and from disk
        P.require_inventory({w: weeks[w] for w in ("16", "17")}, schedule)
    extra = pd.concat([schedule, pd.DataFrame([{"game_id": "g18b", "week": 18, "kickoff": SUNDAY}])])
    with pytest.raises(SystemExit, match="official games"):
        P.require_inventory(weeks, extra)
    with pytest.raises(SystemExit, match="share one"):
        P.require_inventory({w: {**v, "receipt_comment_id": 1} for w, v in weeks.items()}, schedule)


def test_only_a_proven_non_participant_is_void():
    stats, snaps, schedule = _final()
    stats["targets"] = 6.0
    graded = P.attach_outcomes(_frozen(), stats, snaps, schedule)
    ids = {"P1", "P2", "P9"}
    assert list(P.require_explained(graded, stats, ids).grade) == ["GRADED", "GRADED", "VOID_DID_NOT_PLAY"]
    with pytest.raises(SystemExit, match="no explained outcome"):  # id not linked, so absence proves nothing
        P.require_explained(graded, stats, ids - {"P9"})
    with pytest.raises(SystemExit, match="no explained outcome"):  # targeted, yet no offensive snap
        P.require_explained(graded, pd.concat([stats, stats.head(1).assign(player_id="P9")]), ids)
    late = P.attach_outcomes(_frozen(), stats, snaps, schedule.assign(home_score=np.nan))
    with pytest.raises(SystemExit, match="NOT_FINAL"):
        P.require_explained(late, stats, ids)
