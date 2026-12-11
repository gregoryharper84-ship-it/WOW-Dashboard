"""WOW Native Research Engine: offline contract, acquisition, rights, dedup and handoff tests."""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.wow_specialized_swarm import consume_research_receipts  # noqa: E402
from v17.certified_model_factory import receive_research_handoff  # noqa: E402
from v17.native_research import contract, rights  # noqa: E402
from v17.native_research.contract import BlockerInput, build_task, schedule_decision  # noqa: E402
from v17.native_research.extract import ResultRow, find_league_files, parse_results_csv  # noqa: E402
from v17.native_research.fetcher import FetchBlocked, NativeFetcher, canonical_url  # noqa: E402
from v17.native_research.runner import (run_native_research,  # noqa: E402
                                        soccer_results_research_after_forward)
from v17.native_research.store import MemoryResearchStore  # noqa: E402
from v17.native_research.verify import cross_check, results_freshness  # noqa: E402

NOW = datetime(2026, 11, 26, 4, 0, tzinfo=timezone.utc)
OF_URL = "https://raw.githubusercontent.com/openfootball/football.json/master/2026-27/en.1.json"
TEAMS = [("Arsenal", "Chelsea"), ("Liverpool", "Everton"), ("Man Utd", "Spurs"), ("Wolves", "Brentford"),
         ("Fulham", "Brighton"), ("Leeds", "Burnley")]
OF_NAMES = {"Man Utd": "Manchester United FC", "Spurs": "Tottenham Hotspur FC", "Wolves": "Wolverhampton Wanderers FC"}


def _matches():
    rows = []
    for week in range(3):
        for i, (h, a) in enumerate(TEAMS):
            rows.append((date(2026, 8, 22) + timedelta(days=7 * week), h, a, (i + week) % 4, i % 3))
    return rows


def openfootball_json(stale: bool = True) -> bytes:
    out = []
    for day, h, a, hg, ag in _matches():
        out.append({"date": day.isoformat(), "team1": OF_NAMES.get(h, h + " FC"),
                    "team2": OF_NAMES.get(a, a + " FC"), "score": {"ft": [hg, ag]}})
    if stale:  # past-dated rounds with no result
        out.append({"date": "2026-10-03", "team1": "Arsenal FC", "team2": "Leeds FC"})
    return json.dumps({"matches": out}).encode()


def candidate_csv(conflict: bool = False, latest: str = "2026-11-23") -> bytes:
    lines = ["gw,date,time,home,away,ft_home,ft_away"]
    for n, (day, h, a, hg, ag) in enumerate(_matches()):
        if conflict and n == 0:
            hg += 3
        lines.append(f"1,{day.isoformat()},15:00,{h},{a},{hg},{ag}")
    lines.append(f"12,{latest},15:00,Arsenal,Leeds,2,1")
    return ("\n".join(lines) + "\n").encode()


README_NC = b"""# results

## How it is built
Merges ESPN, FotMob and OpenLigaDB.

## License and attribution
Shared for informational, non-commercial use. You may not sell it. Attribute by linking here.
"""
README_CC0 = b"# results\n\n## License\nData released under CC0 1.0 public domain dedication.\n"


class _Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        pass


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, headers=None, **kwargs):
        self.calls.append((url, dict(headers or {})))
        assert "Authorization" not in (headers or {}) and "Cookie" not in (headers or {})
        for key, value in self.routes.items():
            if url.startswith(key) or (key.startswith("search:") and "/search/repositories" in url):
                return value(url, headers or {}) if callable(value) else _Resp(*value)
        return _Resp(404)


def routes(*, readme=README_NC, csv=None, search_items=None, of_stale=True):
    items = [{"full_name": "acme/results", "name": "results", "pushed_at": "2026-11-25T00:00:00Z",
              "default_branch": "main", "license": None}] if search_items is None else search_items
    return {
        "https://raw.githubusercontent.com/robots.txt": (404,),
        OF_URL: (200, openfootball_json(of_stale)),
        "search:": (200, json.dumps({"items": items}).encode()),
        "https://api.github.com/repos/acme/results/git/trees/main": (200, json.dumps({"tree": [
            {"path": "data/ENG_1_premier-league/results_2627.csv", "type": "blob"},
            {"path": "data/AUT_1_bundesliga/results_2627.csv", "type": "blob"},
            {"path": "README.md", "type": "blob"}]}).encode()),
        "https://api.github.com/repos/acme/results": (200, json.dumps(
            {"default_branch": "main", "license": None, "pushed_at": "2026-11-25T00:00:00Z"}).encode()),
        "https://raw.githubusercontent.com/acme/results/main/data/ENG_1_premier-league/results_2627.csv":
            (200, csv if csv is not None else candidate_csv()),
        "https://raw.githubusercontent.com/acme/results/main/README.md": (200, readme, {"ETag": '"r1"'}),
    }


def fetcher(session, **kw):
    return NativeFetcher(session=session, min_interval_s=0, sleep=lambda s: None, **kw)


def blocker(league="EPL", context=None):
    return BlockerInput(sport="SOCCER", league=league, season="2026-27",
                        market_route=f"SOCCER:{league}:OUTRIGHT_WINNER:THREE_WAY_1X2",
                        specialist_id=f"SOCCER_1X2_MULTINOMIAL_LOGIT_V1_{league}",
                        blocker_code="SOCCER_SOURCE_RESULTS_STALE", candidate_ready=True,
                        context=context or {"source": "OPENFOOTBALL:football.json"})


def run(store, session, now=NOW, blockers=None):
    return run_native_research(store, blockers or [blocker()], fetcher=fetcher(session), now=now, owner="test")


# -- 1. blocker -> task ----------------------------------------------------------
def test_blocker_maps_to_deterministic_task_reusing_certification_inventory():
    a, b = build_task(blocker()), build_task(blocker())
    assert a.task_id == b.task_id and len(a.task_id) == 64
    assert a.certification_status != "CERTIFIED_ROUTE"
    assert "CURRENT_DATA_NOT_CERTIFIED" in a.certification_blockers
    assert a.required_source_type == "RESULTS_FEED" and a.priority == 1
    assert a.missing_evidence_field == "official_results_current"
    assert build_task(blocker("LALIGA")).task_id != a.task_id
    unmapped = build_task(BlockerInput(sport="NBA", market_route="NBA:X", specialist_id="s", blocker_code="ODD"))
    assert unmapped.researchable is False
    assert schedule_decision(unmapped, None, [], now=NOW).reason == "NOT_RESEARCHABLE"


# -- 2-5, 7, 10: end to end ------------------------------------------------------
def test_end_to_end_discovers_verifies_persists_searches_and_hands_off():
    store, session = MemoryResearchStore(), FakeSession(routes())
    receipt = run(store, session)
    task = receipt["tasks"][0]
    assert receipt["status"] == "COMPLETED" and receipt["spend_usd"] == 0 and receipt["paid_providers_used"] == []
    assert task["outcome"] == "CANDIDATE_VERIFIED_RIGHTS_REVIEW_REQUIRED"
    assert (task["progress_before"], task["progress_after"]) == (0, 3)
    assert task["remaining_blockers"][0] == "SOCCER_SOURCE_RESULTS_STALE"  # never erased
    hosts = {urlsplit(u).hostname for u, _ in session.calls}
    assert hosts <= {"raw.githubusercontent.com", "api.github.com"}  # no Firecrawl, no Tavily
    findings = {f["finding_type"]: f for f in store.tables["wow_nre_findings"].values()}
    cand = findings["CANDIDATE_SOURCE"]
    assert cand["freshness"] == "FRESH" and cand["conflict_status"] == "CONSISTENT"
    assert cand["verification"]["file"] == "data/ENG_1_premier-league/results_2627.csv"  # not Austria
    assert findings["INCUMBENT_SOURCE_STATUS"]["freshness"] == "STALE"
    docs = store.tables["wow_nre_documents"]
    for doc_id in cand["document_ids"]:
        doc = docs[doc_id]
        assert doc["acquisition_receipt_sha256"] == contract.sha256_json(doc["acquisition_receipt"])
        assert doc["body"] is None  # non-commercial terms: metadata only
    right = next(iter(store.tables["wow_nre_source_rights"].values()))
    assert right["production_use_authorized"] is False and right["unresolved_upstream_rights"] is True
    assert right["commercial_restrictions"] == ["NON_COMMERCIAL_ONLY"]
    hits = store.search("results fresh", sport="SOCCER", league="EPL", evidence_type="RESULTS_DATASET")
    assert hits and hits[0]["title"].startswith("acme/results")
    assert store.search("dataset", team="Arsenal")
    assert task["factory_status"] == "HELD"
    attempt = next(iter(store.tables["wow_nre_research_attempts"].values()))
    factory = attempt["receipt"]["factory"]["factory_receipt"]
    assert factory["code"] == "FACTORY_HANDOFF_SOURCE_RIGHTS_REVIEW_REQUIRED"
    assert factory["certification_performed"] is False and factory["can_execute"] is False
    assert not cand["accepted_for_handoff"]


def test_clear_cc0_source_reaches_independent_review_queue_but_never_production():
    store = MemoryResearchStore()
    task = run(store, FakeSession(routes(readme=README_CC0)))["tasks"][0]
    assert task["outcome"] == "CANDIDATE_VERIFIED_PENDING_INDEPENDENT_REVIEW"
    assert task["factory_status"] == "QUEUED_FOR_INDEPENDENT_SOURCE_REVIEW"
    assert task["remaining_blockers"] == ["SOCCER_SOURCE_RESULTS_STALE", "SOURCE_INDEPENDENT_REVIEW_REQUIRED"]
    right = next(iter(store.tables["wow_nre_source_rights"].values()))
    assert right["production_use_authorized"] is False and right["review_status"] == "PENDING_INDEPENDENT_REVIEW"
    terms = [d for d in store.tables["wow_nre_documents"].values() if d["evidence_type"] == "SOURCE_TERMS"]
    assert terms and terms[0]["body"]  # storage permitted: body retained


def test_no_candidate_is_an_evidence_backed_negative_result():
    store = MemoryResearchStore()
    task = run(store, FakeSession(routes(search_items=[])))["tasks"][0]
    assert task["outcome"] == "NO_SOURCE_FOUND" and task["progress_after"] == 1
    neg = [f for f in store.tables["wow_nre_findings"].values() if f["finding_type"] == "NEGATIVE_RESULT"]
    assert neg and neg[0]["verification"]["queries"]


def test_failed_probe_is_not_reported_as_a_negative_result():
    r = routes()
    r["https://api.github.com/repos/acme/results"] = (500,)
    r = {"https://api.github.com/repos/acme/results": (500,), **r}
    store = MemoryResearchStore()
    task = run(store, FakeSession(r))["tasks"][0]
    assert task["outcome"] == "ACQUISITION_FAILED"
    assert not [f for f in store.tables["wow_nre_findings"].values() if f["finding_type"] == "NEGATIVE_RESULT"]


# -- 6. Swarm -------------------------------------------------------------------
def test_swarm_consumes_persisted_receipt_and_rejects_tampering():
    store = MemoryResearchStore()
    run(store, FakeSession(routes()))
    receipt = next(iter(store.tables["wow_nre_research_attempts"].values()))["receipt"]["swarm_receipt"]
    persisted = json.loads(json.dumps(receipt))  # jsonb round trip
    out = consume_research_receipts([persisted], "soccer_epl")
    assert len(out["consumed"]) == 1 and out["network_calls"] == 0 and out["evidence_only"] is True
    assert "SOCCER_SOURCE_RESULTS_STALE" in out["remaining_blockers"]
    assert consume_research_receipts([{**persisted, "outcome": "X"}], "soccer_epl")["rejected"] == [
        "NRE_RECEIPT_DIGEST_MISMATCH"]
    assert consume_research_receipts([persisted], "soccer_spain_la_liga")["rejected"] == [
        "NRE_RECEIPT_LEAGUE_MISMATCH"]
    assert consume_research_receipts([persisted], "basketball_nba")["rejected"] == ["NRE_RECEIPT_SPORT_MISMATCH"]
    forged = {k: v for k, v in persisted.items() if k != "receipt_sha256"} | {"can_execute": True}
    forged["receipt_sha256"] = contract.sha256_json(forged)
    assert consume_research_receipts([forged], "soccer_epl")["rejected"] == ["NRE_RECEIPT_AUTHORITY_INVALID"]


# -- 8. dedup and scheduling -----------------------------------------------------
def test_unchanged_blocker_is_not_researched_again():
    store, session = MemoryResearchStore(), FakeSession(routes())
    run(store, session)
    calls = len(session.calls)
    again = run(store, session, now=NOW + timedelta(hours=2))["tasks"][0]
    assert again["decision"] == "DEDUP_UNCHANGED" and len(session.calls) == calls
    assert len(store.tables["wow_nre_research_attempts"]) == 1
    changed = run(store, session, now=NOW + timedelta(hours=3),
                  blockers=[blocker(context={"source": "OPENFOOTBALL:football.json", "frozen": "new"})])
    assert changed["tasks"][0]["decision"] == "NEW_EVIDENCE"
    later = run(store, FakeSession(routes()), now=NOW + timedelta(days=4),
                blockers=[blocker(context={"source": "OPENFOOTBALL:football.json", "frozen": "new"})])
    assert later["tasks"][0]["decision"] == "FRESHNESS_TRIGGER"
    docs_before = len(store.tables["wow_nre_documents"])
    assert later["tasks"][0]["documents_duplicate"] >= 1  # identical content is not stored twice
    assert len(store.tables["wow_nre_documents"]) == docs_before


def test_transient_failures_retry_with_backoff_and_daily_limit():
    task = build_task(blocker())
    prior = {"blocker_fingerprint": task.blocker_fingerprint}
    fail = lambda h: {"outcome": "ACQUISITION_FAILED", "finished_at": (NOW + timedelta(hours=h)).isoformat()}  # noqa: E731
    assert schedule_decision(task, prior, [fail(0)], now=NOW + timedelta(minutes=30)).reason == "RETRY_BACKOFF"
    assert schedule_decision(task, prior, [fail(0)], now=NOW + timedelta(hours=1)).reason == "AUTHORIZED_RETRY"
    assert schedule_decision(task, prior, [fail(0), fail(1), fail(5)], now=NOW + timedelta(hours=6)).reason \
        == "RETRY_LIMIT_REACHED"
    held = {**prior, "lease_expires_at": (NOW + timedelta(minutes=5)).isoformat()}
    assert schedule_decision(task, held, [fail(0)], now=NOW).reason == "LEASE_HELD"


def test_lease_blocks_a_second_writer():
    store = MemoryResearchStore()
    store.now = NOW
    task = build_task(blocker())
    store.create_task({"task_id": task.task_id})
    assert store.claim_task(task.task_id, "a", 300) is True
    assert store.claim_task(task.task_id, "b", 300) is False


# -- 9. fail closed --------------------------------------------------------------
def test_conflicting_source_fails_closed():
    store = MemoryResearchStore()
    task = run(store, FakeSession(routes(csv=candidate_csv(conflict=True))))["tasks"][0]
    assert task["outcome"] == "CONFLICTING_EVIDENCE" and task["factory_status"] is None
    assert "SOURCE_EVIDENCE_CONFLICT" in task["remaining_blockers"]


def test_stale_candidate_is_never_verified():
    store = MemoryResearchStore()
    task = run(store, FakeSession(routes(csv=candidate_csv(latest="2026-09-01"))))["tasks"][0]
    assert task["outcome"] == "CANDIDATE_FOUND_UNVERIFIED"


def test_fetcher_refuses_unapproved_hosts_redirects_robots_and_access_controls():
    def redirect(url, headers):
        return _Resp(302, headers={"Location": "https://evil.example/data.csv"})

    session = FakeSession({"https://raw.githubusercontent.com/robots.txt": (404,),
                           "https://raw.githubusercontent.com/a/b/main/x": redirect,
                           "https://raw.githubusercontent.com/a/b/main/paywall": (402,),
                           "https://api.github.com/repos/a/b": (403, b"", {"X-RateLimit-Remaining": "0"})})
    f = fetcher(session)
    for url, code in (("https://www.tavily.com/search", "NRE_DOMAIN_NOT_APPROVED"),
                      ("http://raw.githubusercontent.com/a", "NRE_URL_NOT_HTTPS"),
                      ("https://raw.githubusercontent.com/a/b/main/x", "NRE_DOMAIN_NOT_APPROVED"),
                      ("https://raw.githubusercontent.com/a/b/main/paywall", "NRE_ACCESS_RESTRICTED"),
                      ("https://api.github.com/repos/a/b", "NRE_SOURCE_RATE_LIMITED")):
        with pytest.raises(FetchBlocked) as exc:
            f.get(url)
        assert exc.value.code == code
    robots = FakeSession({"https://example.org/robots.txt": (200, b"User-agent: *\nDisallow: /private\n")})
    g = fetcher(robots, approved_domains={"example.org"})
    with pytest.raises(FetchBlocked) as exc:
        g.get("https://example.org/private/x")
    assert exc.value.code == "NRE_ROBOTS_DISALLOWED"
    denied = fetcher(FakeSession({"https://example.org/robots.txt": (503,)}), approved_domains={"example.org"})
    with pytest.raises(FetchBlocked) as exc:
        denied.get("https://example.org/x")  # no robots evidence: fail closed
    assert exc.value.code == "NRE_ROBOTS_DISALLOWED"


def test_budget_etag_and_canonical_urls():
    assert canonical_url("https://API.github.com:443/x?b=2&a=1&utm_source=z#frag") == "https://api.github.com/x?a=1&b=2"
    session = FakeSession({"https://raw.githubusercontent.com/robots.txt": (404,),
                           "https://raw.githubusercontent.com/a": lambda u, h: _Resp(
                               304 if h.get("If-None-Match") == '"e1"' else 200, b"x", {"ETag": '"e1"'})})
    f = fetcher(session, max_requests=3)
    first = f.get("https://raw.githubusercontent.com/a/1")
    assert first.content_sha256 and first.etag == '"e1"'
    assert f.get("https://raw.githubusercontent.com/a/2", etag='"e1"').not_modified is True
    with pytest.raises(FetchBlocked) as exc:
        f.get("https://raw.githubusercontent.com/a/3")
    assert exc.value.code == "NRE_RETRIEVAL_BUDGET_EXHAUSTED"


# -- rights and verification -----------------------------------------------------
def test_software_license_is_never_a_data_license():
    rec = rights.assess_source_rights("s", software_spdx="MIT", terms_text="Code for scraping matches.",
                                      terms_url=None, robots_permitted=True, assessed_at=NOW)
    assert rec["software_license_not_data_license"] is True
    assert rec["model_training_permitted"] == "UNRESOLVED" and rec["production_use_authorized"] is False
    assert rights.storage_status(rec) == "METADATA_ONLY_RIGHTS_UNRESOLVED"
    cc0 = rights.assess_source_rights("s", software_spdx=None, terms_text="CC0 public domain dedication; uses ESPN",
                                      terms_url=None, robots_permitted=True, assessed_at=NOW)
    assert cc0["production_use_permitted"] == "UPSTREAM_RIGHTS_UNRESOLVED"  # compilation of a third party
    assert rights.training_permitted(cc0) is False
    share_alike = rights.assess_source_rights(
        "ftn", software_spdx=None, terms_text="FTN data is licensed CC BY-SA 4.0.",
        terms_url=None, robots_permitted=True, assessed_at=NOW,
    )
    assert "SHARE_ALIKE_REVIEW_REQUIRED" in share_alike["commercial_restrictions"]
    assert rights.training_permitted(share_alike) is False


def test_prop_line_terms_allow_internal_model_training_but_restrict_redistribution():
    terms = """
    Keep your own records, including after you cancel. Store data locally for research and backtests.
    Build models and use AI tools (ChatGPT, Claude and others) on the data: yes.
    PropLine grants a non-exclusive right to call the PropLine API for your own internal use,
    including building applications, models, websites, bots, and tools that consume our data.
    You may surface PropLine-derived insights inside your own product.
    Bulk redistribution of PropLine data is prohibited. You may not resell, sublicense,
    publish as a dataset, or share with third parties any substantial portion of the data.
    You may not share your API key.
    Licensed Data is included only on plans at USD 39 per month or more and currently covers
    Caesars, bet365 and Circa.
    """
    rec = rights.assess_source_rights(
        "prop-line:betmgm-betrivers-subset", software_spdx=None, terms_text=terms,
        terms_url="https://prop-line.com/terms", robots_permitted=True, assessed_at=NOW,
        source_context={"books": ["BetMGM", "BetRivers"]},
    )
    assert rec["model_training_permitted"] == "YES"
    assert rec["storage_permitted"] == "YES"
    assert rec["automated_acquisition_permitted"] == "YES"
    assert rec["research_access"] == "AUTHENTICATED_API_KEY_REQUIRED"
    assert rec["commercial_restrictions"] == [
        "BULK_REDISTRIBUTION_PROHIBITED", "API_KEY_NONTRANSFERABLE"
    ]
    evidence_kinds = {item["kind"] for item in rec["evidence"]}
    assert "api_key_nontransferable" in evidence_kinds
    context_evidence = next(item for item in rec["evidence"] if item["kind"] == "licensed_data_context")
    assert context_evidence["books"] == ["betmgm", "betrivers"]
    assert context_evidence["licensed_books_in_scope"] == []
    assert rights.training_permitted(rec) is True
    # Internal model-building permission is not a production-use grant.
    assert rec["production_use_permitted"] == "UNRESOLVED"
    unverified_scope = rights.assess_source_rights(
        "prop-line:unknown-book-scope", software_spdx=None, terms_text=terms,
        terms_url="https://prop-line.com/terms", robots_permitted=True, assessed_at=NOW,
    )
    assert "LICENSED_DATA_BOOK_SCOPE_UNVERIFIED" in unverified_scope["commercial_restrictions"]
    assert rights.training_permitted(unverified_scope) is False
    assert rights.storage_status(unverified_scope) == "METADATA_ONLY_RIGHTS_UNRESOLVED"
    under_tier = rights.assess_source_rights(
        "prop-line:caesars-under-tier", software_spdx=None, terms_text=terms,
        terms_url="https://prop-line.com/terms", robots_permitted=True, assessed_at=NOW,
        source_context={"books": ["Caesars"], "plan_price_usd": 29},
    )
    assert "LICENSED_DATA_PLAN_MINIMUM_NOT_MET" in under_tier["commercial_restrictions"]
    assert rights.training_permitted(under_tier) is False
    assert rights.storage_status(under_tier) == "METADATA_ONLY_RIGHTS_UNRESOLVED"
    licensed_tier = rights.assess_source_rights(
        "prop-line:caesars-licensed-tier", software_spdx=None, terms_text=terms,
        terms_url="https://prop-line.com/terms", robots_permitted=True, assessed_at=NOW,
        source_context={"books": ["Caesars"], "plan_price_usd": 39},
    )
    assert rights.training_permitted(licensed_tier) is True
    assert rights.storage_status(licensed_tier) == "STORAGE_PERMITTED"
    assert rec["production_use_authorized"] is False
    assert rec["review_status"] == "PENDING_INDEPENDENT_REVIEW"


def test_disney_espn_terms_explicitly_hold_ai_training_and_automated_extraction():
    terms = """
    A limited license for personal, noncommercial use only, with no right to reproduce,
    distribute, make available or transform any Disney Product, including in connection
    with any use, creation, development, modification, prompting, fine-tuning, training,
    testing, benchmarking or validation of any artificial intelligence tool.
    You agree that you will not access, monitor, copy or extract Disney Products using
    a robot, spider, script, or other automated means, including for AI tools or data mining.
    Commercial or business-related use is prohibited absent express written permission.
    """
    rec = rights.assess_source_rights(
        "espn:disney-us-terms", software_spdx=None, terms_text=terms,
        terms_url="https://disneytermsofuse.com/english/", robots_permitted=True, assessed_at=NOW,
    )
    assert rec["storage_permitted"] == "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
    assert rec["model_training_permitted"] == "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
    assert rec["automated_acquisition_permitted"] == "NO"
    assert rec["research_access"] == "TERMS_RESTRICTED"
    assert "AI_TRAINING_TESTING_BENCHMARKING_VALIDATION_PROHIBITED" in rec["commercial_restrictions"]
    assert "AUTOMATED_EXTRACTION_PROHIBITED" in rec["commercial_restrictions"]
    assert rights.training_permitted(rec) is False
    assert rec["production_use_authorized"] is False


def test_mlb_stats_api_noncommercial_nonbulk_terms_remain_held():
    terms = """
    Only individual, non-commercial, non-bulk use of the Materials is permitted and any
    other use is prohibited without prior written authorization from MLBAM.
    Authorized users are prohibited from using the Materials in any commercial manner
    other than as expressly authorized by MLBAM.
    """
    rec = rights.assess_source_rights(
        "mlbam:stats-api-copyright-notice", software_spdx=None, terms_text=terms,
        terms_url="https://gdx.mlb.com/components/copyright.txt", robots_permitted=True, assessed_at=NOW,
    )
    assert rec["model_training_permitted"] == "NON_COMMERCIAL_ONLY"
    assert rec["production_use_permitted"] == "NO_WITHOUT_PRIOR_WRITTEN_AUTHORIZATION"
    assert "NON_BULK_USE_ONLY" in rec["commercial_restrictions"]
    evidence_kinds = {item["kind"] for item in rec["evidence"]}
    assert "non_bulk_use_only" in evidence_kinds
    assert "PRIOR_WRITTEN_AUTHORIZATION_REQUIRED" in rec["commercial_restrictions"]
    assert rights.training_permitted(rec) is False


def test_nflverse_stats_player_general_repository_license_does_not_clear_release_scope():
    terms = """
    Most nflverse data releases are licensed CC BY 4.0. FTN data are licensed
    CC BY-SA 4.0. The stats_player release contains player summary statistics
    created by nflfastR::calculate_stats().
    """
    rec = rights.assess_source_rights(
        "github:nflverse/nflverse-data:release:stats_player", software_spdx=None, terms_text=terms,
        terms_url="https://github.com/nflverse/nflverse-data/releases/tag/stats_player",
        robots_permitted=True, assessed_at=NOW,
        source_context={"release_specific_license_verified": False},
    )
    assert rec["data_license_label"] == "MULTIPLE_LICENSES_UNRESOLVED"
    assert rec["model_training_permitted"] == "UNRESOLVED_RELEASE_SPECIFIC_LICENSE"
    assert rec["storage_permitted"] == "UNRESOLVED_RELEASE_SPECIFIC_LICENSE"
    assert rec["production_use_permitted"] == "UNRESOLVED_RELEASE_SPECIFIC_LICENSE"
    assert "RELEASE_SPECIFIC_LICENSE_UNVERIFIED" in rec["commercial_restrictions"]
    assert rec["unresolved_upstream_rights"] is True
    assert rights.training_permitted(rec) is False


def test_hypothetical_nflverse_release_specific_license_evidence_can_enable_research_only():
    # Hypothetical positive fixture only; it is not evidence that the current
    # stats_player release has been independently cleared.
    terms = "This hypothetical stats_player release is explicitly licensed CC BY 4.0."
    rec = rights.assess_source_rights(
        "github:nflverse/nflverse-data:release:stats_player", software_spdx=None, terms_text=terms,
        terms_url="https://github.com/nflverse/nflverse-data/releases/tag/stats_player",
        robots_permitted=True, assessed_at=NOW,
        source_context={
            "release_specific_license_verified": True,
            "release_commit_sha": "a" * 40,
            "release_license_evidence_sha256": "b" * 64,
            "upstream_rights_cleared": True,
            "source_review_receipt_status": "PASS",
            "source_review_receipt_id": "source-rights-review-123",
            "source_review_reviewer_identity": "independent-reviewer",
            "source_review_receipt_sha256": "c" * 64,
        },
    )
    assert rec["data_license_label"] == "CC-BY-4.0"
    assert rec["model_training_permitted"] == "YES"
    assert rights.training_permitted(rec) is True


def test_negated_model_training_and_storage_language_overrides_affirmative_phrases():
    terms = """
    Data licensed CC BY 4.0.
    You may not build models and use AI tools on the data.
    You may not store data locally for research and backtests.
    """
    rec = rights.assess_source_rights(
        "test:negated-training-storage", software_spdx=None, terms_text=terms,
        terms_url="https://example.invalid/terms", robots_permitted=True, assessed_at=NOW,
    )
    assert rec["model_training_permitted"] == "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
    assert rec["storage_permitted"] == "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
    assert rights.training_permitted(rec) is False
    assert rights.storage_status(rec) == "METADATA_ONLY_RIGHTS_UNRESOLVED"


def test_affirmative_script_access_is_not_automated_extraction_prohibited():
    terms = "Data licensed CC BY 4.0. You may access the data using a script."
    rec = rights.assess_source_rights(
        "test:affirmative-script-access", software_spdx=None, terms_text=terms,
        terms_url="https://example.invalid/terms", robots_permitted=True, assessed_at=NOW,
    )
    assert rec["automated_acquisition_permitted"] == "YES"
    assert "AUTOMATED_EXTRACTION_PROHIBITED" not in rec["commercial_restrictions"]


def test_prohibited_automated_extraction_is_detected_with_negative_language():
    terms = (
        "You will not access, monitor, copy or extract these data using any "
        "robot, spider, scraper, script, software, code or automated means."
    )
    rec = rights.assess_source_rights(
        "test:prohibited-automated-extraction", software_spdx=None, terms_text=terms,
        terms_url="https://example.invalid/terms", robots_permitted=True, assessed_at=NOW,
    )
    assert rec["automated_acquisition_permitted"] == "NO"
    assert "AUTOMATED_EXTRACTION_PROHIBITED" in rec["commercial_restrictions"]


def test_freshness_cross_check_and_league_file_selection():
    rows = parse_results_csv(candidate_csv().decode())
    assert results_freshness(rows, NOW)["status"] == "FRESH"
    stale = rows + [ResultRow(date(2026, 11, 1), "A", "B", None, None)]
    assert results_freshness(stale, NOW)["status"] == "STALE"
    from v17.native_research.extract import parse_openfootball
    ref = parse_openfootball(json.loads(openfootball_json())["matches"])
    assert cross_check(rows, ref)["status"] == "CONSISTENT"
    assert cross_check(rows, ref)["overlap"] >= 10
    paths = ["d/AUT_1_bundesliga/results_2627.csv", "d/GER_2_2-bundesliga/results_2627.csv",
             "d/GER_1_bundesliga/results_2627.csv", "d/BRA_1_serie-a/results_2627.csv"]
    assert find_league_files(paths, "BUNDESLIGA", "2026-27") == ["d/GER_1_bundesliga/results_2627.csv"]
    assert find_league_files(paths, "SERIE_A", "2026-27") == []


# -- factory and hook ------------------------------------------------------------
def test_factory_rejects_probability_and_authority_in_handoff():
    base = {"schema_version": "WOW_NRE_FACTORY_HANDOFF_V1", "task_id": "t", "finding_id": "f", "sport": "SOCCER",
            "league": "EPL", "season": "2026-27", "blocker_code": "B", "source_id": "s", "freshness": "FRESH",
            "conflict_status": "CONSISTENT", "rights_id": "r",
            "rights": {"model_training_permitted": "YES", "unresolved_upstream_rights": False,
                       "commercial_restrictions": []},
            "evidence_only": True, "prediction_authority": False, "production_use_authorized": False,
            "can_execute": False}
    assert receive_research_handoff(base)["status"] == "QUEUED_FOR_INDEPENDENT_SOURCE_REVIEW"
    assert receive_research_handoff({**base, "win_probability": 0.6})["code"] == "FACTORY_HANDOFF_PROBABILITY_FORBIDDEN"
    assert receive_research_handoff({**base, "can_execute": True})["code"] == "FACTORY_HANDOFF_AUTHORITY_INVALID"
    assert receive_research_handoff({**base, "conflict_status": "CONFLICT"})["status"] == "HELD"
    restricted_distribution = {
        **base,
        "rights": {
            "model_training_permitted": "YES",
            "unresolved_upstream_rights": False,
            "commercial_restrictions": ["BULK_REDISTRIBUTION_PROHIBITED"],
        },
    }
    assert receive_research_handoff(restricted_distribution)["status"] == "QUEUED_FOR_INDEPENDENT_SOURCE_REVIEW"
    noncommercial = {
        **base,
        "rights": {
            "model_training_permitted": "NON_COMMERCIAL_ONLY",
            "unresolved_upstream_rights": False,
            "commercial_restrictions": ["NON_COMMERCIAL_ONLY"],
        },
    }
    assert receive_research_handoff(noncommercial)["code"] == "FACTORY_HANDOFF_SOURCE_RIGHTS_REVIEW_REQUIRED"
    for out in (receive_research_handoff(base), receive_research_handoff({})):
        assert out["certification_performed"] is False and out["probability_publishable"] is False


def test_maintenance_hook_researches_only_stale_leagues_and_never_raises(monkeypatch):
    seen = {}

    def fake_run(store, blockers, **kw):
        seen["leagues"] = [b.league for b in blockers]
        raise RuntimeError("boom")

    monkeypatch.setattr("v17.native_research.runner.run_native_research", fake_run)
    forward = {"leagues": {"EPL": {"blocked_by_code": {"SOCCER_SOURCE_RESULTS_STALE": 3}, "registration_id": "r"},
                           "BUNDESLIGA": {"status": "COMPLETED", "blocked_by_code": {}},
                           "LALIGA": {"blocked_by_code": {"SOCCER_KICKOFF_TIME_UNVERIFIED": 2}}}}
    with pytest.raises(RuntimeError):
        soccer_results_research_after_forward(object(), forward, now=NOW, intake_issues=())
    assert seen["leagues"] == ["EPL"]
    assert soccer_results_research_after_forward(object(), {"leagues": {}}, now=NOW, intake_issues=())["status"] \
        == "NO_RESEARCHABLE_BLOCKERS"


def test_nba_lineup_hook_emits_separate_injury_and_starter_blockers_while_producer_absent(monkeypatch):
    from v17.native_research.runner import NBA_LINEUP_BLOCKERS, nba_lineup_research_after_maintenance

    seen = {}

    def fake_run(store, blockers, **kw):
        seen["blockers"] = list(blockers)
        return {"status": "COMPLETED", "tasks": [], "spend_usd": 0, "can_execute": False}

    monkeypatch.setattr("v17.native_research.runner.run_native_research", fake_run)
    out = nba_lineup_research_after_maintenance(object(), intake_issues=(), event_api=SimpleNamespace(), now=NOW)
    assert out["producer_present"] is False and out["can_execute"] is False and out["spend_usd"] == 0
    codes = [b.blocker_code for b in seen["blockers"]]
    assert codes == list(NBA_LINEUP_BLOCKERS) == ["NBA_INJURY_REPORT_UNAVAILABLE", "NBA_LINEUP_EVIDENCE_SOURCE_MISSING"]
    tasks = [build_task(b) for b in seen["blockers"]]
    # An injury report never stands in for confirmed starters: two tasks, two source types.
    assert [t.required_source_type for t in tasks] == ["INJURY_REPORT_FEED", "LINEUP_FEED"]
    assert len({t.task_id for t in tasks}) == 2 and all(t.researchable for t in tasks)
    for b in seen["blockers"]:
        assert (b.sport, b.season, b.market_route) == ("NBA", "2026-27", "NBA:TEAM_EVENT:OUTRIGHT_WINNER")
        assert b.context["producer"] == "event_api.hydrate_nba_features" and b.leads == ()


def test_nba_lineup_hook_stops_only_when_the_producer_declares_an_authorized_source(monkeypatch):
    from v17.native_research.runner import nba_lineup_research_after_maintenance

    def must_not_run(*a, **kw):
        raise AssertionError("research must not run once an authorized lineup source is bound")

    monkeypatch.setattr("v17.native_research.runner.run_native_research", must_not_run)
    api = SimpleNamespace(hydrate_nba_features=lambda r: {}, nba_lineup_source_authorized=True)
    out = nba_lineup_research_after_maintenance(object(), intake_issues=(), event_api=api, now=NOW)
    assert out["status"] == "NO_RESEARCHABLE_BLOCKERS" and out["producer_present"] is True
    assert out["lineup_source_authorized"] is True and out["tasks"] == [] and out["can_execute"] is False


@pytest.mark.parametrize("declared", [None, False, "true", 1])
def test_nba_lineup_hook_keeps_researching_when_a_producer_has_no_authorized_source(monkeypatch, declared):
    """A features-only producer, or one returning typed unavailability, leaves the scorer
    failing closed; binding it must not switch research off. Only literal True counts."""
    from v17.native_research.runner import nba_lineup_research_after_maintenance

    seen = {}

    def fake_run(store, blockers, **kw):
        seen["blockers"] = list(blockers)
        return {"status": "COMPLETED", "tasks": [], "spend_usd": 0, "can_execute": False}

    monkeypatch.setattr("v17.native_research.runner.run_native_research", fake_run)
    api = SimpleNamespace(hydrate_nba_features=lambda r: {"status": "NBA_LINEUP_SOURCE_UNAVAILABLE"})
    if declared is not None:
        api.nba_lineup_source_authorized = declared
    out = nba_lineup_research_after_maintenance(object(), intake_issues=(), event_api=api, now=NOW)
    assert out["producer_present"] is True and out["lineup_source_authorized"] is False
    assert [b.blocker_code for b in seen["blockers"]] == ["NBA_INJURY_REPORT_UNAVAILABLE",
                                                           "NBA_LINEUP_EVIDENCE_SOURCE_MISSING"]
    bound_tasks = [build_task(b) for b in seen["blockers"]]
    # Binding a producer is new evidence: the fingerprint changes, the task identity does not.
    unbound = nba_lineup_research_after_maintenance(object(), intake_issues=(), event_api=None, now=NOW)
    assert unbound["producer_present"] is False
    unbound_tasks = [build_task(b) for b in seen["blockers"]]
    assert [t.task_id for t in bound_tasks] == [t.task_id for t in unbound_tasks]
    assert all(a.blocker_fingerprint != b.blocker_fingerprint for a, b in zip(bound_tasks, unbound_tasks))


def test_nba_lineup_hook_fingerprints_match_production_tasks(monkeypatch):
    """Today's unbound context must keep the task IDs and fingerprints already stored in
    production (12-01 18:59 UTC), so this change causes no re-research churn."""
    from v17.native_research.runner import nba_lineup_research_after_maintenance

    seen = {}
    monkeypatch.setattr("v17.native_research.runner.run_native_research",
                        lambda store, blockers, **kw: seen.update(blockers=list(blockers)) or {"tasks": []})
    nba_lineup_research_after_maintenance(object(), intake_issues=(), event_api=None, now=NOW)
    got = {b.blocker_code: build_task(b) for b in seen["blockers"]}
    assert {code: (t.task_id[:4], t.blocker_fingerprint) for code, t in got.items()} == {
        "NBA_INJURY_REPORT_UNAVAILABLE": ("26a3", "7b6833a446e3bd9c1f504705b56bff7d62b69d6519afde0f3b54d7d7a50b07b7"),
        "NBA_LINEUP_EVIDENCE_SOURCE_MISSING":
            ("3bc1", "e2c69349414c872d61a30645d667a4dcb4fb77019646c52f62bd9ef9c1ffb125"),
    }


def test_nba_lineup_hook_deduplicates_daily_calls(monkeypatch):
    from v17.native_research.runner import nba_lineup_research_after_maintenance

    monkeypatch.setattr("v17.native_research.store.SupabaseResearchStore", lambda db: db)
    store = MemoryResearchStore()
    empty = {"https://raw.githubusercontent.com/robots.txt": (404,), "search:": (200, b'{"items": []}')}
    first = nba_lineup_research_after_maintenance(store, intake_issues=(), now=NOW, fetcher=fetcher(FakeSession(empty)))
    assert [t["decision"] for t in first["tasks"]] == ["NEW_TASK", "NEW_TASK"]
    assert {t["outcome"] for t in first["tasks"]} == {"NO_SOURCE_FOUND"}
    attempts = len(store.tables["wow_nre_research_attempts"])
    session = FakeSession(empty)
    again = nba_lineup_research_after_maintenance(store, intake_issues=(), now=NOW + timedelta(days=1), fetcher=fetcher(session))
    assert "NEW_TASK" not in [t["decision"] for t in again["tasks"]]
    assert len(store.tables["wow_nre_research_attempts"]) == attempts and session.calls == []
    assert again["spend_usd"] == 0 and again["paid_providers_used"] == []


def test_run_never_raises_on_store_failure():
    class Broken(MemoryResearchStore):
        def load_task(self, task_id):
            from v17.native_research.store import StoreError
            raise StoreError("NRE_DB_42P01")

    out = run(Broken(), FakeSession(routes()))
    assert out["status"] == "COMPLETED" and out["tasks"][0]["code"] == "NRE_DB_42P01"
    assert out["can_execute"] is False and out["prediction_authority"] is False


# -- external intake (temporary ChatGPT handoff) and prop feeds ------------------
from v17.native_research.intake import (blockers_from_submissions, fetch_submissions,  # noqa: E402
                                        parse_comment, validate_submission)


def _evidence(**over):
    body = {"schema_version": "WOW_EXTERNAL_RESEARCH_EVIDENCE_V1", "sport": "SOCCER", "league": "EPL",
            "season": "2026-27", "blocker_code": "SOCCER_SOURCE_RESULTS_STALE",
            "sources": [{"url": "https://github.com/acme/results", "claimed_license": "CC0"},
                        {"url": "https://www.example-feed.com/epl", "title": "paid feed"}]}
    return {**body, **over}


def _comment(payload, author="gregoryharper84-ship-it", cid=1):
    return {"id": cid, "user": {"login": author}, "created_at": "2026-11-26T03:00:00Z",
            "body": "notes\n```wow-research-evidence\n" + json.dumps(payload) + "\n```\n"}


def test_intake_accepts_only_owner_structured_evidence_and_refuses_probabilities():
    ok, code = validate_submission(parse_comment(_comment(_evidence())["body"])[0], author="gregoryharper84-ship-it")
    assert code is None and [lead.kind for lead in ok["leads"]] == ["GITHUB_REPOSITORY", "URL"]
    assert validate_submission(_evidence(), author="someone-else")[1] == "NRE_INTAKE_AUTHOR_NOT_ALLOWED"
    assert validate_submission(_evidence(win_probability=0.7), author="gregoryharper84-ship-it")[1] \
        == "NRE_INTAKE_SCHEMA_INVALID"
    nested = _evidence(sources=[{"url": "https://github.com/a/b", "note": "x"}], summary="ok")
    assert validate_submission(nested, author="gregoryharper84-ship-it")[1] is None
    bad_src = _evidence(sources=[{"url": "https://github.com/a/b", "confidence": 0.9}])
    assert validate_submission(bad_src, author="gregoryharper84-ship-it")[1] == "NRE_INTAKE_FORBIDDEN_FIELD"
    assert validate_submission(_evidence(blocker_code="MAKE_PICKS"), author="gregoryharper84-ship-it")[1] \
        == "NRE_INTAKE_BLOCKER_UNMAPPED"
    assert validate_submission(_evidence(sources=[{"url": "http://x.test"}]),
                               author="gregoryharper84-ship-it")[1] == "NRE_INTAKE_URL_INVALID"
    assert parse_comment("```wow-research-evidence\n{not json\n```")[0]["_invalid"] == "NRE_INTAKE_JSON_INVALID"


def test_intake_lead_is_verified_natively_and_unapproved_domains_are_not_fetched():
    r = routes(search_items=[])  # native search finds nothing; the reported lead must carry it
    r["https://api.github.com/repos/gregoryharper84-ship-it/WOW-Dashboard/issues/2880/comments"] = (
        200, json.dumps([_comment(_evidence()), _comment(_evidence(), author="mallory", cid=2)]).encode())
    session = FakeSession(r)
    f = fetcher(session)
    subs = fetch_submissions(f, (2880,))
    assert len(subs["accepted"]) == 1 and subs["rejected"][0]["code"] == "NRE_INTAKE_AUTHOR_NOT_ALLOWED"
    blockers = blockers_from_submissions(subs["accepted"])
    store = MemoryResearchStore()
    task = run_native_research(store, blockers, fetcher=f, now=NOW, owner="t")["tasks"][0]
    assert task["outcome"] == "CANDIDATE_VERIFIED_RIGHTS_REVIEW_REQUIRED" or \
        task["outcome"] == "CANDIDATE_VERIFIED_PENDING_INDEPENDENT_REVIEW"
    assert all(urlsplit(u).hostname != "www.example-feed.com" for u, _ in session.calls)
    url_finding = [x for x in store.tables["wow_nre_findings"].values() if x["source_id"].startswith("url:")][0]
    assert url_finding["verification"]["domain_approval_required"] == "www.example-feed.com"
    assert url_finding["outcome"] == "CANDIDATE_FOUND_UNVERIFIED"
    attempt = next(iter(store.tables["wow_nre_research_attempts"].values()))
    intake = [s for s in attempt["strategies"] if s["strategy"] == "EXTERNAL_EVIDENCE_INTAKE"][0]
    assert intake["verified"] == 1  # learning credits the handoff only for natively verified sources
    native = [s for s in attempt["strategies"] if s["strategy"] == "GITHUB_DATASET_DISCOVERY"][0]
    assert native["verified"] == 0  # and does not credit native search for the reported lead
    # Same blocker with a new lead is new evidence; identical leads are not.
    same = blockers_from_submissions(subs["accepted"])[0]
    assert build_task(same).blocker_fingerprint == build_task(blockers[0]).blocker_fingerprint
    more = _evidence(sources=[{"url": "https://github.com/other/feed"}])
    extra = blockers_from_submissions(subs["accepted"] + [{"comment_id": 9, "submission":
                                      validate_submission(more, author="gregoryharper84-ship-it")[0]}])[0]
    assert build_task(extra).blocker_fingerprint != build_task(blockers[0]).blocker_fingerprint


def test_prop_feed_blocker_surfaces_candidates_with_rights_but_never_verifies():
    nfl = BlockerInput(sport="NFL", market_route="NFL:PLAYER_PROP", specialist_id="NFL_PROP",
                       blocker_code="NFLVERSE_INJURY_REPORT_STALE", season="2026")
    task = build_task(nfl)
    assert task.required_source_type == "INJURY_REPORT_FEED" and task.priority == 1
    r = {"https://raw.githubusercontent.com/robots.txt": (404,),
         "search:": (200, json.dumps({"items": [{"full_name": "acme/injuries", "default_branch": "main",
                                                 "pushed_at": "2026-11-25T00:00:00Z", "license": None}]}).encode()),
         "https://raw.githubusercontent.com/acme/injuries/main/README.md": (200, README_NC)}
    store = MemoryResearchStore()
    out = run_native_research(store, [nfl], fetcher=fetcher(FakeSession(r)), now=NOW, owner="t")["tasks"][0]
    assert out["outcome"] == "CANDIDATE_FOUND_UNVERIFIED" and out["factory_status"] is None
    assert out["remaining_blockers"] == ["NFLVERSE_INJURY_REPORT_STALE", "SOURCE_FRESHNESS_UNVERIFIED"]
    right = next(iter(store.tables["wow_nre_source_rights"].values()))
    assert right["unresolved_upstream_rights"] is True and right["production_use_authorized"] is False
    empty = {"https://raw.githubusercontent.com/robots.txt": (404,), "search:": (200, b'{"items": []}')}
    neg = run_native_research(MemoryResearchStore(), [nfl], fetcher=fetcher(FakeSession(empty)), now=NOW,
                              owner="t")["tasks"][0]
    assert neg["outcome"] == "NO_SOURCE_FOUND"


# -- NBA lineup evidence: specialist code -> one research task -------------------
def nba_lineup_blocker(code: str = "NBA_LINEUP_EVIDENCE_SOURCE_MISSING") -> BlockerInput:
    return BlockerInput(sport="NBA", season="2026-27", market_route="NBA:TEAM_EVENT:OUTRIGHT_WINNER",
                        specialist_id="NBA_GAME_WIN_PROBABILITY_EXPERT_V1", blocker_code=code)


def test_nba_specialist_blocker_codes_share_one_deduplicated_task():
    from v17.native_research.contract import canonical_blocker_code

    canonical = build_task(nba_lineup_blocker())
    assert canonical.researchable and canonical.required_source_type == "LINEUP_FEED"
    for code in ("NBA_LINEUP_EVIDENCE_MISSING", "NBA_STARTING_ROTATION_NOT_CONFIRMED",
                 "NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED", "NBA_LINEUP_UPDATE_TIMESTAMP_MISSING"):
        alias = build_task(nba_lineup_blocker(code))
        assert canonical_blocker_code(code) == "NBA_LINEUP_EVIDENCE_SOURCE_MISSING"
        # Same missing evidence: one identity and one fingerprint, never a fork.
        assert (alias.task_id, alias.blocker_fingerprint) == (canonical.task_id, canonical.blocker_fingerprint)
        assert alias.blocker_code == "NBA_LINEUP_EVIDENCE_SOURCE_MISSING" and alias.researchable
    injury = build_task(nba_lineup_blocker("NBA_INJURY_REPORT_NOT_CURRENT"))
    assert injury.task_id == build_task(nba_lineup_blocker("NBA_INJURY_REPORT_UNAVAILABLE")).task_id
    assert injury.required_source_type == "INJURY_REPORT_FEED"


def test_canonicalization_never_changes_a_mapped_task_identity():
    """Every spec key is already its own canonical form, and the identity formula is
    the pre-canonicalization one byte for byte, so stored production tasks keep their
    task_id and blocker_fingerprint."""
    for code in contract.RESEARCH_SPECS:
        blocker = BlockerInput(sport="NBA", league="NBA", season="2026-27",
                               market_route="NBA:TEAM_EVENT:OUTRIGHT_WINNER",
                               specialist_id="NBA_GAME_WIN_PROBABILITY_EXPERT_V1", candidate_id="cand",
                               blocker_code=code, context={"source": "PRODUCTION"})
        task = build_task(blocker)
        assert contract.canonical_blocker_code(code) == code
        assert task.task_id == contract.sha256_json({
            "schema": "WOW_NRE_TASK_IDENTITY_V1", "sport": "NBA", "league": "NBA", "season": "2026-27",
            "market_route": "NBA:TEAM_EVENT:OUTRIGHT_WINNER",
            "specialist_id": "NBA_GAME_WIN_PROBABILITY_EXPERT_V1", "candidate_id": "cand",
            "blocker_code": code, "missing_evidence_field": task.missing_evidence_field})
        assert task.blocker_fingerprint == contract.sha256_json(
            {"blocker_code": code, "context": {"source": "PRODUCTION"}})


def test_every_lineup_evidence_gap_the_nba_scorer_reports_is_researchable():
    """Guards the mapping: a new specialist hold that nothing researches is a defect."""
    from v17.nba_current_pregame_scorer import LINEUP_EVIDENCE_GAP_CODES

    for code in LINEUP_EVIDENCE_GAP_CODES:
        task = build_task(nba_lineup_blocker(code))
        assert task.researchable and task.blocker_code in contract.RESEARCH_SPECS
        assert task.required_source_type in {"LINEUP_FEED", "INJURY_REPORT_FEED"}


def test_external_intake_accepts_the_specialist_code_as_the_same_blocker():
    from v17.native_research.intake import blockers_from_submissions, validate_submission

    payload = {"schema_version": "WOW_EXTERNAL_RESEARCH_EVIDENCE_V1", "sport": "NBA", "season": "2026-27",
               "blocker_code": "NBA_LINEUP_EVIDENCE_MISSING",
               "market_route": "NBA:TEAM_EVENT:OUTRIGHT_WINNER",
               "specialist_id": "NBA_GAME_WIN_PROBABILITY_EXPERT_V1",
               "sources": [{"url": "https://github.com/owner/lineups"}]}
    sub, code = validate_submission(payload, author="gregoryharper84-ship-it")
    assert code is None and sub["blocker_code"] == "NBA_LINEUP_EVIDENCE_SOURCE_MISSING"
    report = build_task(blockers_from_submissions([{"comment_id": 1, "submission": sub}])[0])
    assert report.task_id == build_task(nba_lineup_blocker()).task_id
    assert report.required_source_type == "LINEUP_FEED"


# -- current-season evidence gate before hydration -------------------------------
def test_season_evidence_rejects_previous_season_and_never_assumes_current():
    from v17.native_research.verify import season_evidence

    assert season_evidence("2026-27 confirmed starters", "2026-27")["status"] == "CURRENT_SEASON_NAMED"
    assert season_evidence("2026/2027 injury report", "2026-27")["status"] == "CURRENT_SEASON_NAMED"
    prior = season_evidence("Archive: 2025-26 season only", "2026-27")
    assert prior["status"] == "PRIOR_SEASON_ONLY" and prior["observed"] == ["2025-26"]
    assert season_evidence("no season stated", "2026-27")["status"] == "SEASON_UNSTATED"
    assert season_evidence("2025-26 then 2026-27", "2026-27")["status"] == "CURRENT_SEASON_NAMED"
    # Only a previous span is previous-season evidence: a later span, a bare year and a
    # short numeric pair all stay unverified rather than being rejected.
    future = season_evidence("Planning for 2027-28", "2026-27")
    assert future["status"] == "OTHER_SEASON_ONLY" and future["observed"] == ["2027-28"]
    assert season_evidence("Bare 2026 reference", "2026-27")["status"] == "SEASON_UNSTATED"
    assert season_evidence("final score 26-27", "2026-27")["status"] == "SEASON_UNSTATED"
    # A date is not a span season, so it must never make a source previous-season.
    assert season_evidence("Updated 2024-11-05 and stable", "2026-27")["status"] == "SEASON_UNSTATED"
    assert season_evidence("Updated 2024-11", "2026-27")["status"] == "SEASON_UNSTATED"
    assert season_evidence("Copyright 2024-05", "2026-27")["status"] == "SEASON_UNSTATED"
    # A four-digit second year is a real span; a non-consecutive one is not.
    assert season_evidence("2025-2026 season", "2026-27")["status"] == "PRIOR_SEASON_ONLY"
    assert season_evidence("2024-2026 comparison", "2026-27")["status"] == "SEASON_UNSTATED"
    # Single-year seasons: current is provable, and a span label can never make an NFL
    # task previous-season evidence (2025-26 is that league's 2025 season).
    assert season_evidence("2026 injury report", "2026")["status"] == "CURRENT_SEASON_NAMED"
    assert season_evidence("Copyright 2024", "2026")["status"] == "SEASON_UNSTATED"
    assert season_evidence("2025-26 archive", "2026")["status"] == "SEASON_UNSTATED"


def test_previous_season_feed_candidate_is_rejected_before_any_hydration():
    store = MemoryResearchStore()
    r = routes(readme=b"# lineups\n\n2025-26 season archive. CC0 1.0 public domain dedication.\n")
    out = run_native_research(store, [nba_lineup_blocker()], fetcher=fetcher(FakeSession(r)), now=NOW,
                              owner="t")["tasks"][0]
    assert out["outcome"] == "NO_SOURCE_FOUND" and out["progress_after"] == 1
    assert out["remaining_blockers"] == ["NBA_LINEUP_EVIDENCE_SOURCE_MISSING", "NO_CANDIDATE_SOURCE"]
    findings = list(store.tables["wow_nre_findings"].values())
    assert not [f for f in findings if f["finding_type"] == "CANDIDATE_SOURCE"]
    rejection = [f for f in findings if f["verification"].get("rejected") == "PRIOR_SEASON_ONLY"]
    assert rejection and rejection[0]["freshness"] == "STALE"
    assert store.tables["wow_nre_source_rights"] == {}  # rejected before rights assessment


def test_a_dated_readme_is_not_rejected_as_previous_season():
    store = MemoryResearchStore()
    r = routes(readme=b"# lineups\n\nSource API documented 2024-11-05. CC0 1.0 public domain dedication.\n")
    out = run_native_research(store, [nba_lineup_blocker()], fetcher=fetcher(FakeSession(r)), now=NOW,
                              owner="t")["tasks"][0]
    assert out["outcome"] == "CANDIDATE_FOUND_UNVERIFIED"
    findings = list(store.tables["wow_nre_findings"].values())
    assert [f for f in findings if f["finding_type"] == "CANDIDATE_SOURCE"]
    assert not [f for f in findings if f["verification"].get("rejected")]


def test_only_a_previous_span_season_source_is_rejected():
    store = MemoryResearchStore()
    r = routes(readme=b"# lineups\n\nPlanning for the 2027-28 season. CC0 1.0 public domain dedication.\n")
    out = run_native_research(store, [nba_lineup_blocker()], fetcher=fetcher(FakeSession(r)), now=NOW,
                              owner="t")["tasks"][0]
    assert out["outcome"] == "CANDIDATE_FOUND_UNVERIFIED"
    findings = list(store.tables["wow_nre_findings"].values())
    candidate = [f for f in findings if f["finding_type"] == "CANDIDATE_SOURCE"][0]
    assert candidate["verification"]["season_evidence"] == "OTHER_SEASON_ONLY"
    assert not [f for f in findings if f["verification"].get("rejected")]


def test_feed_discovery_queries_include_the_current_season():
    session = FakeSession(routes())
    run_native_research(MemoryResearchStore(), [nba_lineup_blocker()], fetcher=fetcher(session), now=NOW,
                        owner="t")
    searches = [url for url, _ in session.calls if "/search/repositories" in url]
    assert searches and any("2026-27" in url for url in searches)


def _nba_personnel_comment(code="NBA_INJURY_REPORT_UNAVAILABLE", url="https://www.example-feed.com/injury",
                           cid=1, author="gregoryharper84-ship-it", **overrides):
    payload = {"schema_version": "WOW_EXTERNAL_RESEARCH_EVIDENCE_V1", "sport": "NBA",
               "season": "2026-27", "market_route": "NBA:TEAM_EVENT:OUTRIGHT_WINNER",
               "specialist_id": "NBA_GAME_WIN_PROBABILITY_EXPERT_V1", "blocker_code": code,
               "sources": [{"url": url}]}
    return _comment({**payload, **overrides}, author=author, cid=cid)


def test_nba_hook_consumes_only_matching_owner_leads_without_duplicate_tasks(monkeypatch):
    from v17.native_research.runner import nba_lineup_research_after_maintenance
    comments = [
        _nba_personnel_comment(),
        _nba_personnel_comment(cid=2),
        _nba_personnel_comment("NBA_STARTING_ROTATION_NOT_CONFIRMED",
                               "https://www.example-feed.com/starters", cid=3),
        _nba_personnel_comment(url="https://bad.test/old", season="2025-26", cid=4),
        _nba_personnel_comment(url="https://bad.test/other", market_route="NBA:PLAYER_PROP", cid=5),
        _nba_personnel_comment(url="https://bad.test/author", author="mallory", cid=6),
    ]
    endpoint = "https://api.github.com/repos/gregoryharper84-ship-it/WOW-Dashboard/issues/2880/comments"
    session = FakeSession({endpoint: (200, json.dumps(comments).encode())})
    seen = []
    monkeypatch.setattr("v17.native_research.runner.run_native_research",
                        lambda store, blockers, **kw: seen.extend(blockers) or {"tasks": []})
    out = nba_lineup_research_after_maintenance(object(), now=NOW, fetcher=fetcher(session))
    assert len(seen) == 2
    by_code = {b.blocker_code: b for b in seen}
    assert [l.locator for l in by_code["NBA_INJURY_REPORT_UNAVAILABLE"].leads] == [
        "https://www.example-feed.com/injury"]
    assert [l.locator for l in by_code["NBA_LINEUP_EVIDENCE_SOURCE_MISSING"].leads] == [
        "https://www.example-feed.com/starters"]
    assert {build_task(b).task_id for b in seen} == {
        build_task(nba_lineup_blocker(code)).task_id for code in by_code}
    assert out["intake"]["accepted"] == 3
    assert out["intake"]["rejected"][0]["code"] == "NRE_INTAKE_AUTHOR_NOT_ALLOWED"
    assert all(urlsplit(url).hostname == "api.github.com" for url, _ in session.calls)


def test_soccer_hook_does_not_reschedule_nba_personnel_intake(monkeypatch):
    endpoint = "https://api.github.com/repos/gregoryharper84-ship-it/WOW-Dashboard/issues/2880/comments"
    comments = [_nba_personnel_comment(), _comment(_evidence(), cid=2)]
    seen = []
    monkeypatch.setattr("v17.native_research.runner.run_native_research",
                        lambda store, blockers, **kw: seen.extend(blockers) or {"tasks": []})
    soccer_results_research_after_forward(object(), {}, now=NOW,
        fetcher=fetcher(FakeSession({endpoint: (200, json.dumps(comments).encode())})))
    assert len(seen) == 1 and seen[0].sport == "SOCCER"


def test_nba_hook_unchanged_leads_deduplicate_without_provider_refetch(monkeypatch):
    from v17.native_research.runner import nba_lineup_research_after_maintenance
    monkeypatch.setattr("v17.native_research.store.SupabaseResearchStore", lambda db: db)
    endpoint = "https://api.github.com/repos/gregoryharper84-ship-it/WOW-Dashboard/issues/2880/comments"
    routes_for_intake = {endpoint: (200, json.dumps([_nba_personnel_comment()]).encode()),
                         "search:": (200, b'{"items": []}')}
    store = MemoryResearchStore()
    first = nba_lineup_research_after_maintenance(store, now=NOW,
        fetcher=fetcher(FakeSession(routes_for_intake)))
    assert len(first["tasks"]) == 2
    attempts = len(store.tables["wow_nre_research_attempts"])
    second_session = FakeSession(routes_for_intake)
    again = nba_lineup_research_after_maintenance(store, now=NOW + timedelta(minutes=1),
        fetcher=fetcher(second_session))
    assert all(t["decision"] == "DEDUP_UNCHANGED" for t in again["tasks"])
    assert len(store.tables["wow_nre_research_attempts"]) == attempts
    assert len(second_session.calls) == 1 and second_session.calls[0][0].startswith(endpoint)
    assert again["can_execute"] is False and again["spend_usd"] == 0


def test_nba_hook_intake_outage_preserves_leads_and_deduplicates_recovery(monkeypatch):
    from copy import deepcopy
    from v17.native_research.runner import nba_lineup_research_after_maintenance

    monkeypatch.setattr("v17.native_research.store.SupabaseResearchStore", lambda db: db)
    endpoint = "https://api.github.com/repos/gregoryharper84-ship-it/WOW-Dashboard/issues/2880/comments"
    good_routes = {endpoint: (200, json.dumps([_nba_personnel_comment()]).encode()),
                   "search:": (200, b'{"items": []}')}
    store = MemoryResearchStore()
    first = nba_lineup_research_after_maintenance(store, now=NOW,
        fetcher=fetcher(FakeSession(good_routes)))
    assert len(first["tasks"]) == 2
    before = deepcopy(store.tables)
    outage_session = FakeSession({endpoint: (503,)})
    outage = nba_lineup_research_after_maintenance(store, now=NOW + timedelta(minutes=1),
        fetcher=fetcher(outage_session))
    assert outage["status"] == "FAILED" and outage["tasks"] == []
    assert outage["intake"]["code"] == "NRE_SOURCE_HTTP_FAILED"
    assert outage["can_execute"] is False and outage["prediction_authority"] is False
    assert outage["spend_usd"] == 0
    assert store.tables == before
    assert all(url.startswith(endpoint) for url, _ in outage_session.calls)
    recovery_session = FakeSession(good_routes)
    recovered = nba_lineup_research_after_maintenance(store, now=NOW + timedelta(minutes=2),
        fetcher=fetcher(recovery_session))
    assert len(recovered["tasks"]) == 2
    assert all(t["decision"] == "DEDUP_UNCHANGED" for t in recovered["tasks"])
    assert store.tables["wow_nre_research_attempts"] == before["wow_nre_research_attempts"]
    assert len(recovery_session.calls) == 1 and recovery_session.calls[0][0].startswith(endpoint)
