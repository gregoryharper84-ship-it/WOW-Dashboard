"""Identity / timestamp mapping proofs for WOW-MTCE-001 Phase 2."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17.nba_team_event_identity_mapping import (
    AUTHORITATIVE_ESPN_BARE_TO_PREFIXED,
    analyze_identity_fragmentation,
    resolve_espn_team_id,
)
from v17.universal_inhouse_trainer import (
    load_nba_team_event_empirical_corpus,
    nba_team_event_empirical_corpus_path,
)


def test_authoritative_franchise_aliases_cover_thirty_teams():
    for i in range(1, 31):
        bare = str(i)
        assert AUTHORITATIVE_ESPN_BARE_TO_PREFIXED[bare] == f"espn-{bare}"
        resolved = resolve_espn_team_id(bare)
        assert resolved["authoritative"] is True
        assert resolved["canonical"] == f"espn-{bare}"
        assert resolved["original"] == bare


def test_unmapped_bare_id_fails_closed():
    resolved = resolve_espn_team_id("999999")
    assert resolved["authoritative"] is False
    assert resolved["status"] == "ESPN_ID_ALIAS_AUTHORITY_REQUIRED"
    assert resolved["canonical"] is None


def test_prefixed_passthrough_preserves_original():
    resolved = resolve_espn_team_id("espn-18")
    assert resolved["canonical"] == "espn-18"
    assert resolved["original"] == "espn-18"
    assert resolved["status"] == "ALREADY_PREFIXED"


def test_empirical_corpus_identity_report_flags_missing_scheduled_start():
    corpus = load_nba_team_event_empirical_corpus(nba_team_event_empirical_corpus_path())
    report = analyze_identity_fragmentation(corpus["rows"])
    assert report["can_execute"] is False
    assert report["authoritative_alias_bound"] is False
    assert report["research_alias_hypothesis"] is True
    assert report["scheduled_start_utc_populated_rows"] == 0
    assert "SCHEDULED_START_UTC_UNPOPULATED_IN_APPROVED_WINDOW" in report["typed_blockers"]
    assert "ESPN_FRANCHISE_CROSSWALK_UNVERIFIED" in report["typed_blockers"]
    assert report["bare_id_count"] == 0
    assert report["prefixed_id_count"] >= 30
