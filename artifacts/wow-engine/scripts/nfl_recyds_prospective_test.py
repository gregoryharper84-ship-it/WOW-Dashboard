"""Prospective test of the NFL receiving-yards challenger (#1939). Research only.

freeze: write one week's forecasts, incumbent and challenger, before kickoff.
grade:  one look, after the last week is final. The rules are PROSPECTIVE_TEST
        in nfl_recyds_zero_target_challenger.py.

Forecasts go to a file in the repository, never to production tables. The
file's own clock is not proof. manifest.json lists every week and game that must
be frozen, each file's sha256, and the GitHub comment that published that sha256
before kickoff. Grading reads those comments from the GitHub API itself (`gh`)
and stops if any of them is missing or does not match.

    python -I scripts/nfl_recyds_prospective_test.py freeze --data-dir DIR --week 16
    python -I scripts/nfl_recyds_prospective_test.py grade --data-dir DIR
can_execute=false
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import nfl_recyds_zero_target_challenger as Z  # noqa: E402

FREEZE_DIR = Z.DATA / "nfl_recyds_prospective"
MANIFEST_NAME = "manifest.json"
REPOSITORY = "gregoryharper84-ship-it/WOW-Dashboard"
RECEIPT_ISSUE = 3356
RECEIPT_AUTHOR = "gregoryharper84-ship-it"
REQUIRED_WEEKS = ("16", "17", "18")
SEASON = 2026
PINNED = {"incumbent": Z.INCUMBENT_PATH, "challenger": Z.CHALLENGER_PATH}
Z95_ONE_SIDED = 1.644854


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def load_schedule(data_dir: Path) -> pd.DataFrame:
    games = pd.read_csv(data_dir / "games.csv", low_memory=False)
    games = games[games.season.eq(SEASON) & games.game_type.eq("REG")].copy()
    eastern = ZoneInfo("America/New_York")
    games["kickoff"] = [datetime.fromisoformat(f"{d}T{t}").replace(tzinfo=eastern).astimezone(timezone.utc)
                        for d, t in zip(games.gameday, games.gametime)]
    return games


def rows_digest(rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def calibrators() -> dict[str, Any]:
    return {"incumbent": Z.load_line_replay_calibrator(str(Z.INCUMBENT_PATH), Z.INCUMBENT_VERSION),
            "challenger": Z.load_line_replay_calibrator(str(Z.CHALLENGER_PATH), Z.CHALLENGER_VERSION)}


def load_payload() -> dict[str, Any]:
    artifact = next(a for a in json.loads((Z.DATA / "wow_nfl_prop_artifacts_v1.json").read_text())
                    if a["stat_type"] == "RECEIVING_YARDS")
    if artifact["artifact_checksum"] != Z.B.ARTIFACT_CHECKSUM:
        raise SystemExit("frozen receiving-yards artifact changed; refusing")
    return artifact["artifact_payload"]


# --- freeze -------------------------------------------------------------------

def eligible_rows(stats: pd.DataFrame, schedule: pd.DataFrame, roster: pd.DataFrame, week: int,
                  now: datetime) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Every rostered player with ten earlier targeted games whose game has not started."""
    this_week = schedule[schedule.week.eq(week)]
    start = _utc(Z.PROSPECTIVE_TEST["kickoff_at_or_after"])
    games = this_week[[k >= start and k > now for k in this_week.kickoff]]
    if games.empty:
        raise SystemExit("no game in this week is still open to a freeze")
    index = SEASON * 100 + week
    if int(stats.event_index.max()) >= index:
        raise SystemExit("weekly stats already contain this week; history would not be strictly earlier")
    earlier = schedule[schedule.week.lt(week)]
    missing = sorted(set(earlier.game_id.astype(str)) - Z.complete_games(stats))
    if missing:
        raise SystemExit(f"earlier games without complete official stats: {missing[:5]}")
    by_team = {t: g for g in games.itertuples(index=False) for t in (g.home_team, g.away_team)}
    people = roster[roster.week.eq(week) & roster.gsis_id.notna() & roster.team.isin(by_team)]
    teams = people.groupby("gsis_id").team.nunique()
    ambiguous = set(teams[teams.gt(1)].index)
    people = people[~people.gsis_id.isin(ambiguous)].drop_duplicates("gsis_id")
    history = {str(pid): g for pid, g in stats[stats.targets.gt(0)].sort_values(["event_index", "game_id"]).groupby("player_id")}
    rows, short = [], 0
    for p in people.itertuples(index=False):
        prior = history.get(str(p.gsis_id))
        if prior is None or len(prior) < 10:
            short += 1
            continue
        game, last = by_team[p.team], prior.tail(10)
        rows.append({"player_id": str(p.gsis_id), "player_name": p.full_name, "team": p.team, "roster_status": p.status,
                     "game_id": str(game.game_id), "season": SEASON, "week": week,
                     "kickoff_utc": game.kickoff.strftime("%Y-%m-%dT%H:%M:%SZ"), "prior_games": len(prior),
                     "history_last_event_index": int(last.event_index.iloc[-1]), "target": float("nan"),
                     "pairs": tuple(zip(last.receiving_yards.astype(float), last.targets.astype(float)))})
    audit = {"games": sorted(games.game_id.astype(str)), "players_on_two_teams_excluded": len(ambiguous),
             "players_with_fewer_than_ten_prior_games": short}
    return pd.DataFrame(rows).sort_values(["game_id", "player_id"]).reset_index(drop=True), audit


def forecast(rows: pd.DataFrame, payload, cals) -> list[dict[str, Any]]:
    lined = Z.add_lines(rows, payload)
    bucket = Z.B._bucket(lined.line)
    bounds = Z.predictive_bounds(lined, payload, cals)
    support = [(min(r.raw_probability for r in b.rows), max(r.raw_probability for r in b.rows)) for b in cals["challenger"].buckets]
    out = []
    for i, r in enumerate(lined.itertuples(index=False)):
        lo, hi = support[bucket[i]]
        row = {k: getattr(r, k) for k in ("player_id", "player_name", "team", "roster_status", "game_id", "season", "week",
                                          "kickoff_utc", "prior_games", "history_last_event_index")}
        row.update(line=float(r.line), line_offset=float(r.offset), threshold_kind="INTERNAL_PLAYER_MEDIAN",
                   history=[list(p) for p in r.pairs], raw_probability_more=float(r.raw),
                   status="IN_TEST" if lo <= r.raw <= hi else "OUT_OF_DISTRIBUTION_HOLD")
        for name, cal in cals.items():
            p = float(cal.buckets[bucket[i]].coefficients.apply(float(r.raw)))
            row[name] = {"probability_more": round(p, 12), "more_lower_bound": round(float(bounds[name][i, 0]), 12),
                         "less_lower_bound": round(1.0 - float(bounds[name][i, 1]), 12)}
        p = row["challenger"]["probability_more"]
        row["disposition"] = Z.research_disposition("MORE" if p > 0.5 else "LESS", max(p, 1.0 - p))
        out.append(row)
    return out


def load_manifest(out_dir: Path = FREEZE_DIR) -> dict[str, Any]:
    return json.loads((out_dir / MANIFEST_NAME).read_text())


def freeze(data_dir: Path, week: int, now: datetime, out_dir: Path = FREEZE_DIR) -> Path:
    path = out_dir / f"{SEASON}_{week:02d}.json"
    if path.exists():
        raise SystemExit(f"{path.name} is already frozen")
    stats, _, assets = Z.load_sources(data_dir)
    roster = pd.read_csv(data_dir / f"roster_weekly_{SEASON}.csv", low_memory=False)
    assets.update({n: Z._sha(data_dir / n) for n in ("games.csv", f"roster_weekly_{SEASON}.csv")})
    rows, audit = eligible_rows(stats, load_schedule(data_dir), roster, week, now)
    if audit["games"] != sorted(load_manifest()["weeks"][str(week)]["games"]):
        raise SystemExit("the open games are not the games the manifest requires for this week")
    forecasts = forecast(rows, load_payload(), calibrators())
    record = {
        "status": "RESEARCH_ONLY_NOT_PROMOTED", "can_execute": False, "probability_publishable": False,
        "written_to_production": False, "sportsbook_lines_used": False,
        "prospective_test": Z.PROSPECTIVE_TEST, "week": f"{SEASON}_{week:02d}",
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "first_kickoff_utc": min(r["kickoff_utc"] for r in forecasts),
        "model_artifact_checksum": Z.B.ARTIFACT_CHECKSUM,
        "calibrator_versions": {"incumbent": Z.INCUMBENT_VERSION, "challenger": Z.CHALLENGER_VERSION},
        "calibrator_sha256": {n: Z._sha(p) for n, p in PINNED.items()},
        "sources_sha256": assets, "universe": audit, "row_count": len(forecasts), "rows_sha256": rows_digest(forecasts),
        "rows": forecasts,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, sort_keys=True, indent=1) + "\n")
    return path


# --- grade --------------------------------------------------------------------

def github_comment(comment_id: int) -> dict[str, Any]:
    """The comment as GitHub serves it now. Any failure (403, 404, 429, offline) stops the grading."""
    done = subprocess.run(["gh", "api", f"repos/{REPOSITORY}/issues/comments/{int(comment_id)}"],
                          capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise SystemExit(f"GitHub did not return receipt comment {comment_id}; nothing is graded")
    return json.loads(done.stdout)


def published_at(week: dict[str, Any], fetch: Callable[[int], dict[str, Any]]) -> datetime:
    """GitHub's own time for the comment that published this file's sha256."""
    wanted = week["receipt_comment_id"]
    try:
        got = fetch(wanted)
        same = (got["id"] == wanted and got["user"]["login"] == RECEIPT_AUTHOR
                and got["issue_url"] == f"https://api.github.com/repos/{REPOSITORY}/issues/{RECEIPT_ISSUE}")
        body, created, updated = got["body"], got["created_at"], got["updated_at"]
    except (KeyError, TypeError) as exc:
        raise SystemExit("the GitHub receipt is missing a required field") from exc
    if not same:
        raise SystemExit("the GitHub receipt is not the expected comment, author and pull request")
    if not week["file_sha256"] or week["file_sha256"] not in body:
        raise SystemExit("the GitHub receipt does not publish this freeze's sha256")
    if created != updated:
        raise SystemExit("the GitHub receipt was edited after it was posted")
    return _utc(created)


def require_inventory(weeks: dict[str, Any], schedule: pd.DataFrame, required=REQUIRED_WEEKS) -> None:
    """The manifest must list every test-window game of every required week on the official schedule."""
    if set(weeks) != set(required):
        raise SystemExit("the manifest does not list exactly the required weeks")
    start = _utc(Z.PROSPECTIVE_TEST["kickoff_at_or_after"])
    for key in required:
        official = {str(g.game_id) for g in schedule.itertuples(index=False) if int(g.week) == int(key) and g.kickoff >= start}
        if set(weeks[key]["games"]) != official:
            raise SystemExit(f"week {key}: the manifest games are not exactly the official games")
    ids = [w["receipt_comment_id"] for w in weeks.values()]
    if len(set(ids)) != len(ids):
        raise SystemExit("two weeks share one GitHub receipt")


def load_freezes(schedule: pd.DataFrame, out_dir: Path = FREEZE_DIR, *, fetch=github_comment, required=REQUIRED_WEEKS) -> pd.DataFrame:
    """All required weeks, or nothing."""
    official = {str(g.game_id): g for g in schedule.itertuples(index=False)}
    weeks = load_manifest(out_dir)["weeks"]
    names = {f"{SEASON}_{int(w):02d}.json" for w in required}
    if {p.name for p in out_dir.glob(f"{SEASON}_*.json")} != names:
        raise SystemExit("the frozen weeks are not exactly the weeks the test requires")
    require_inventory(weeks, schedule, required)
    rows = []
    for key, week in weeks.items():
        path = out_dir / f"{SEASON}_{int(key):02d}.json"
        if Z._sha(path) != week["file_sha256"]:
            raise SystemExit(f"{path.name}: file does not match the manifest sha256")
        record = json.loads(path.read_text())
        if rows_digest(record["rows"]) != record["rows_sha256"] or len(record["rows"]) != record["row_count"]:
            raise SystemExit(f"{path.name}: rows do not match their checksum")
        if record["prospective_test"] != Z.PROSPECTIVE_TEST:
            raise SystemExit(f"{path.name}: the test rules changed after the freeze")
        if record["model_artifact_checksum"] != Z.B.ARTIFACT_CHECKSUM:
            raise SystemExit(f"{path.name}: the model changed after the freeze")
        if record["calibrator_sha256"] != {n: Z._sha(p) for n, p in PINNED.items()}:
            raise SystemExit(f"{path.name}: a calibrator changed after the freeze")
        if {r["game_id"] for r in record["rows"]} != set(week["games"]):
            raise SystemExit(f"{path.name}: frozen games are not exactly the required games")
        published = published_at(week, fetch)
        for r in record["rows"]:
            game = official.get(r["game_id"])
            if game is None or [game.away_team, game.home_team] != week["games"][r["game_id"]] \
                    or r["team"] not in week["games"][r["game_id"]] or not int(game.week) == r["week"] == int(key):
                raise SystemExit(f"{path.name}: {r['game_id']} does not match the official schedule")
            if published >= min(game.kickoff, _utc(r["kickoff_utc"])):
                raise SystemExit(f"{path.name}: published after the kickoff of {r['game_id']}")
        rows += [{**r, "created_at": record["created_at"]} for r in record["rows"]]
    frame = pd.DataFrame(rows)
    if frame.duplicated(["player_id", "game_id"]).any():
        raise SystemExit("a player-game was frozen twice")
    return frame


def require_explained(graded: pd.DataFrame, stats: pd.DataFrame, linked_ids: set[str]) -> pd.DataFrame:
    """Void is allowed only for a proven non-participant. Any other held row stops the grading."""
    targeted = set(zip(stats[stats.targets.gt(0)].player_id.astype(str), stats[stats.targets.gt(0)].game_id.astype(str)))
    graded = graded.copy()
    void = graded.basis.isin(["NO_OFFENSIVE_SNAP", "PARTICIPATION_UNPROVEN"]) & graded.player_id.isin(linked_ids) \
        & [(p, g) not in targeted for p, g in zip(graded.player_id, graded.game_id)]
    graded.loc[void, "grade"] = "VOID_DID_NOT_PLAY"
    held = graded[graded.grade.eq("HELD")]
    if len(held):
        raise SystemExit(f"{len(held)} frozen rows have no explained outcome: {held.basis.value_counts().to_dict()}; nothing is graded")
    return graded


def attach_outcomes(frozen: pd.DataFrame, stats: pd.DataFrame, snaps: pd.DataFrame, schedule: pd.DataFrame) -> pd.DataFrame:
    """`snaps` must hold every snap-count row, including players without an offensive snap."""
    final = set(schedule[schedule.home_score.notna()].game_id.astype(str)) & Z.complete_games(stats)
    final &= set(snaps.groupby("game_id").team.nunique().loc[lambda n: n.eq(2)].index.astype(str))
    kickoff = dict(zip(schedule.game_id.astype(str), schedule.kickoff))
    stat = {(str(r["player_id"]), str(r["game_id"])): r for r in stats[stats.season.eq(SEASON)].to_dict("records")}
    snap = {(str(r["gsis_id"]), str(r["game_id"])): r for r in snaps[snaps.gsis_id.notna()].to_dict("records")}
    out = []
    for r in frozen.to_dict("records"):
        key = (r["player_id"], r["game_id"])
        if _utc(r["created_at"]) >= kickoff[r["game_id"]]:
            result = {"status": "HELD", "receiving_yards": None, "basis": "FROZEN_AFTER_KICKOFF"}
        else:
            result = Z.settle_receiving_yards(snap.get(key), stat.get(key), stat_source_final=r["game_id"] in final)
        yards = result["receiving_yards"]
        out.append({**r, "grade": result["status"], "basis": result["basis"], "yards": yards,
                    "y": None if yards is None else int(yards > r["line"])})
    return pd.DataFrame(out)


def one_sided_lower(rows: pd.DataFrame, hit: np.ndarray, lower: np.ndarray) -> dict[str, Any]:
    """Both limits must reach the mean served lower bound. The bootstrap keeps one game's picks together."""
    n, h = len(hit), int(hit.sum())
    gap = hit - lower
    boot = [w @ gap / w.sum() for w in Z.cluster_weights(rows, "game", np.random.default_rng(1939)) if w.sum()]
    return {"n": n, "hits": h, "mean_lower_bound": round(float(lower.mean()), 4),
            "wilson_lower": Z.wilson(h, n, Z95_ONE_SIDED)[0],
            "hit_minus_bound_lower_by_game": round(float(np.percentile(boot, 5)), 4)}


def decide(graded: pd.DataFrame) -> dict[str, Any]:
    ok = graded[graded.grade.eq("GRADED")]
    test = ok[ok.status.eq("IN_TEST")].reset_index(drop=True)
    rules, out = Z.PROSPECTIVE_TEST, {"graded": len(ok), "in_test": len(test), "frozen": len(graded),
                                      "grade_counts": graded.grade.value_counts().to_dict(),
                                      "out_of_distribution_held": int(ok.status.ne("IN_TEST").sum())}
    if len(test) < rules["primary"]["minimum_player_games"]:
        out["primary"] = {"verdict": "INSUFFICIENT_SAMPLE"}
    else:
        test["y"] = test.y.astype(int)
        p = {n: np.array([r["probability_more"] for r in test[n]]) for n in PINNED}
        change = Z.paired_change(test, p["challenger"], p["incumbent"])
        limits = [change["brier"][f"ci95_by_{s}"][1] for s in ("player", "game", "crossed")]
        out["primary"] = {"verdict": "PASS" if max(limits) < 0 else "FAIL", "paired": change}
    high = test[[r["probability_more"] >= Z.HIGH_MORE_HOLD for r in test.challenger]].reset_index(drop=True) if len(test) else test
    if len(high) < rules["high_confidence_more"]["minimum_picks"]:
        out["high_confidence_more"] = {"verdict": "HOLD_INSUFFICIENT_SAMPLE", "n": len(high)}
    else:
        m = one_sided_lower(high, high.y.to_numpy(float), np.array([r["more_lower_bound"] for r in high.challenger]))
        good = m["wilson_lower"] >= m["mean_lower_bound"] and m["hit_minus_bound_lower_by_game"] >= 0
        out["high_confidence_more"] = {"verdict": "PASS" if good else "FAIL", **m}
    return out


def grade(data_dir: Path) -> dict[str, Any]:
    schedule = load_schedule(data_dir)
    if schedule.home_score.isna().any():
        raise SystemExit("ONE_LOOK: the regular season is not final; nothing is graded early")
    stats, _, _ = Z.load_sources(data_dir)
    snaps = pd.read_csv(data_dir / f"snap_counts_{SEASON}.csv", low_memory=False)
    ids = pd.read_csv(data_dir / "players.csv", low_memory=False)[["gsis_id", "pfr_id"]].dropna().drop_duplicates()
    ids = ids[~ids.pfr_id.duplicated(keep=False) & ~ids.gsis_id.duplicated(keep=False)]
    snaps = snaps.merge(ids, left_on="pfr_player_id", right_on="pfr_id", how="left")
    graded = attach_outcomes(load_freezes(schedule), stats, snaps, schedule)
    graded = require_explained(graded, stats, set(ids.gsis_id.astype(str)))
    return {"can_execute": False, "probability_publishable": False, **decide(graded)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=("freeze", "grade"))
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--week", type=int)
    args = ap.parse_args()
    if args.command == "grade":
        print(json.dumps(grade(args.data_dir), indent=1))
        return 0
    if args.week is None:
        ap.error("freeze needs --week")
    path = freeze(args.data_dir, args.week, datetime.now(timezone.utc))
    record = json.loads(path.read_text())
    print(json.dumps({k: v for k, v in record.items() if k not in ("rows", "prospective_test", "sources_sha256")}, indent=1))
    print("file_sha256", Z._sha(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
