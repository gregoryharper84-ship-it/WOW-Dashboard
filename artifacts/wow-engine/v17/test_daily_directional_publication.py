from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from v17.daily_response_contract import read_row_detail_page
from v17.daily_snapshot_runtime import DailySnapshotRequest, run_daily_snapshot

FUTURE_DT = datetime.now(timezone.utc) + timedelta(hours=12)
FUTURE = FUTURE_DT.isoformat()
SLATE_DATE = FUTURE_DT.astimezone(ZoneInfo("America/Chicago")).date().isoformat()


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def gte(self, *_):
        return self

    def lt(self, *_):
        return self

    def order(self, *_, **__):
        return self

    def limit(self, *_):
        return self

    def range(self, start, end):
        self.rows = self.rows[int(start): int(end) + 1]
        return self

    def upsert(self, payload, *_args, **_kwargs):
        if isinstance(payload, list):
            self.rows.extend(payload)
        else:
            self.rows.append(payload)
        return self

    def execute(self):
        return _Result(self.rows if isinstance(self.rows, list) else [])


class _DB:
    def __init__(self):
        self.prop_rows = [
            {
                "source_snapshot_id": "snap-0",
                "event_id": "MLB:0",
                "event_start_time": FUTURE,
                "sport": "MLB",
                "player": "Pitcher 0",
                "stat_type": "PITCHER_STRIKEOUTS",
                "line": 5.5,
                "hydration_status": "PASS",
                "blockers": [],
            }
        ]
        self.detail_rows = []

    def table(self, name):
        if name == "wow_prop_evidence_snapshots":
            return _Query(list(self.prop_rows))
        if name == "wow_v17_daily_run_row_detail":
            return _Query(self.detail_rows)
        return _Query([])


def _qualified():
    return {
        "terminal_label": "MODEL_QUALIFIED_HOLD",
        "verdict_class": "MARKET_BLOCKED",
        "probability_publishable": True,
        "rank_eligible": True,
        "model_qualified": True,
        "pick_rejected": False,
        "blockers": ["MARKET_DATA_UNAVAILABLE"],
        "probability_qualification": {
            "terminal_label": "MODEL_QUALIFIED_HOLD",
            "model_qualified": True,
            "rank_eligible": True,
            "model_evaluated": True,
            "blockers": ["MARKET_DATA_UNAVAILABLE"],
        },
        "calibrated_probability": 0.62,
        "calibrated_probability_lower_bound": 0.57,
        "can_execute": False,
    }


def _publishable_not_rank_eligible():
    return {
        "terminal_label": "MODEL_QUALIFIED_HOLD",
        "verdict_class": "MARKET_BLOCKED",
        "probability_publishable": True,
        "rank_eligible": False,
        "model_qualified": True,
        "pick_rejected": False,
        "blockers": ["MARKET_DATA_UNAVAILABLE"],
        "probability_qualification": {
            "terminal_label": "MODEL_QUALIFIED_HOLD",
            "model_qualified": True,
            "rank_eligible": False,
            "model_evaluated": True,
            "blockers": ["MARKET_DATA_UNAVAILABLE"],
        },
        "calibrated_probability": 0.62,
        "calibrated_probability_lower_bound": 0.57,
        "can_execute": False,
    }


def _rejected():
    return {
        "terminal_label": "NO_LOW_PROBABILITY",
        "verdict_class": "MODEL_REJECTED",
        "probability_publishable": False,
        "rank_eligible": False,
        "model_qualified": False,
        "pick_rejected": True,
        "blockers": [],
        "probability_qualification": {
            "terminal_label": "NO_LOW_PROBABILITY",
            "model_qualified": False,
            "rank_eligible": False,
            "model_evaluated": True,
            "pick_rejected": True,
            "blockers": [],
        },
        "can_execute": False,
    }


def _stale():
    return {
        "terminal_label": "MODEL_INPUTS_INSUFFICIENT",
        "verdict_class": "ACQUISITION_BLOCKED",
        "probability_publishable": False,
        "rank_eligible": False,
        "model_qualified": False,
        "pick_rejected": False,
        "blockers": ["STALE_EVIDENCE"],
        "probability_qualification": {
            "terminal_label": "MODEL_INPUTS_INSUFFICIENT",
            "model_qualified": False,
            "rank_eligible": False,
            "blockers": ["STALE_EVIDENCE"],
        },
        "can_execute": False,
    }


class _Market:
    class ScorePropRequest:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    responses = {}
    default = None

    def score_prop(self, req, _identity):
        direction = str(req.kwargs.get("direction") or "").upper()
        if direction in self.responses:
            return self.responses[direction]
        return self.default


def _run(responses, *, response_mode="COMPACT"):
    market = _Market()
    market.responses = responses
    market.default = responses.get("LESS", _rejected())
    db = _DB()
    result = run_daily_snapshot(
        DailySnapshotRequest(
            requested_slate_date=SLATE_DATE,
            requested_timezone="America/Chicago",
            lanes=["PROPS"],
            max_props=1,
            response_mode=response_mode,
        ),
        db=db,
        market_api=market,
        event_api=object(),
    )
    return result, db


def test_more_direction_is_visible_and_blocked_complement_is_never_promoted():
    result, _ = _run({"MORE": _qualified(), "LESS": _rejected()})
    row = result["rows"][0]

    assert row["row_status"] == "COMPLETED"
    assert row["probability_publishable"] is True
    assert row["any_direction_publishable"] is True
    assert row["row_publication_scope"] == "ROW"
    more = row["directional_publication"]["MORE"]
    assert more["probability_publishable"] is True
    assert more["rank_eligible"] is True
    assert more["model_qualified"] is True
    less = row["directional_publication"]["LESS"]
    assert less["probability_publishable"] is False
    assert less["rank_eligible"] is False
    assert less["model_qualified"] is False
    assert row["can_execute"] is False
    compact_more = next(d for d in row["directions"] if d["direction"] == "MORE")
    compact_less = next(d for d in row["directions"] if d["direction"] == "LESS")
    assert compact_more["probability_publishable"] is True
    assert compact_less["probability_publishable"] is False


def test_publishable_more_without_rank_eligibility_is_inspectable_but_not_promoted():
    result, _ = _run({"MORE": _publishable_not_rank_eligible(), "LESS": _rejected()})
    row = result["rows"][0]

    assert row["row_status"] == "REJECTED"
    assert row["probability_publishable"] is False
    assert row["any_direction_publishable"] is True
    assert row["row_publication_scope"] == "DIRECTION_ONLY"
    more = row["directional_publication"]["MORE"]
    assert more["probability_publishable"] is True
    assert more["rank_eligible"] is False
    assert more["model_qualified"] is True
    less = row["directional_publication"]["LESS"]
    assert less["probability_publishable"] is False
    compact_more = next(d for d in row["directions"] if d["direction"] == "MORE")
    assert compact_more["probability_publishable"] is True
    assert compact_more["probability_rank_eligible"] is False


def test_less_only_publishable_direction_uses_the_same_visibility():
    result, _ = _run({"MORE": _rejected(), "LESS": _publishable_not_rank_eligible()})
    row = result["rows"][0]

    assert row["probability_publishable"] is False
    assert row["any_direction_publishable"] is True
    assert row["row_publication_scope"] == "DIRECTION_ONLY"
    assert row["directional_publication"]["LESS"]["probability_publishable"] is True
    assert row["directional_publication"]["MORE"]["probability_publishable"] is False


def test_neither_direction_qualified_has_no_publication_scope():
    result, _ = _run({"MORE": _rejected(), "LESS": _rejected()})
    row = result["rows"][0]

    assert row["row_status"] == "REJECTED"
    assert row["probability_publishable"] is False
    assert row["any_direction_publishable"] is False
    assert row["row_publication_scope"] == "NONE"
    assert row["directional_publication"]["MORE"]["probability_publishable"] is False
    assert row["directional_publication"]["LESS"]["probability_publishable"] is False


def test_both_directions_qualified_keep_row_level_scope():
    result, _ = _run({"MORE": _qualified(), "LESS": _qualified()})
    row = result["rows"][0]

    assert row["row_status"] == "COMPLETED"
    assert row["probability_publishable"] is True
    assert row["any_direction_publishable"] is True
    assert row["row_publication_scope"] == "ROW"
    assert row["directional_publication"]["MORE"]["probability_publishable"] is True
    assert row["directional_publication"]["LESS"]["probability_publishable"] is True


def test_stale_snapshot_direction_is_not_published_or_promoted():
    result, _ = _run({"MORE": _stale(), "LESS": _stale()})
    row = result["rows"][0]

    assert row["row_status"] == "HELD"
    assert row["probability_publishable"] is False
    assert row["any_direction_publishable"] is False
    assert row["row_publication_scope"] == "NONE"
    assert "STALE_EVIDENCE" in row["directional_publication"]["MORE"]["blockers"]


def test_full_response_and_persisted_detail_keep_direction_visibility_and_row_ceiling():
    result, db = _run(
        {"MORE": _publishable_not_rank_eligible(), "LESS": _rejected()},
        response_mode="FULL",
    )
    row = result["rows"][0]

    assert row["probability_publishable"] is False
    assert row["rank_eligible"] is False
    assert row["result"]["probability_publishable"] is False
    assert row["result"]["rank_eligible"] is False
    assert row["directional_publication"]["MORE"]["probability_publishable"] is True
    assert row["any_direction_publishable"] is True
    assert row["row_publication_scope"] == "DIRECTION_ONLY"
    assert row["can_execute"] is False

    detail = read_row_detail_page(db, run_id=result["run_id"], offset=0, limit=5)
    persisted = detail["rows"][0]["detail"]
    assert persisted["directional_publication"]["MORE"]["probability_publishable"] is True
    assert persisted["probability_publishable"] is False
    assert persisted["any_direction_publishable"] is True
    assert persisted["row_publication_scope"] == "DIRECTION_ONLY"
