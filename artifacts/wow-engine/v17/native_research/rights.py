"""WOW Source Rights Intelligence.

Turns licence and source-use documentation into structured evidence for
independent review. It never authorizes production use, and a software
licence is never read as a licence for the underlying sports data.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any, Mapping

from .contract import sha256_json

SOFTWARE_LICENSES = re.compile(r"^(MIT|Apache-2\.0|GPL-.*|LGPL-.*|AGPL-.*|BSD-.*|MPL-2\.0|ISC|Unlicense)$", re.I)
DATA_LICENSES = (
    ("CC0-1.0", re.compile(r"\bCC0\b|public domain dedication", re.I)),
    ("ODbL-1.0", re.compile(r"\bODbL\b|open database licen[cs]e", re.I)),
    ("CC-BY-SA-4.0", re.compile(r"\bCC[ -]BY[ -]SA\b|attribution[- ]sharealike", re.I)),
    ("CC-BY-4.0", re.compile(r"\bCC[ -]BY\b(?![ -](NC|SA))|creative commons attribution(?![- ](non|share))", re.I)),
    ("CC-BY-NC", re.compile(r"\bCC[ -]BY[ -]NC\b|attribution[- ]noncommercial", re.I)),
)
NON_COMMERCIAL = re.compile(r"non[- ]?commercial|may not (sell|sub-?licen[cs]e|charge)|personal use only|"
                            r"not for commercial", re.I)
NO_SCRAPING = re.compile(r"(no|not permit\w*|prohibit\w*)\s+(automated|scraping|crawl)", re.I)
AI_TRAINING_PROHIBITED = re.compile(
    r"\bno right to\b[\s\S]{0,500}\b(training|fine[- ]?tuning|testing|benchmarking|validation)\b",
    re.I,
)
AUTOMATED_EXTRACTION_PROHIBITED = re.compile(
    r"\b(?:no|may not|must not|will not|shall not|do not|don't|not permitted to|"
    r"prohibited from|prohibit\w*|forbid\w*)\b[\s\S]{0,240}"
    r"\b(?:access|monitor|copy|extract|use|collect|scrape|crawl)\b[\s\S]{0,240}"
    r"\b(?:robot|spider|scraper|script|software|code|automated means)\b|"
    r"\b(?:no|may not|must not|will not|shall not|do not|don't|not permitted to|"
    r"prohibited from|prohibit\w*|forbid\w*)\b[\s\S]{0,240}"
    r"\b(?:robot|spider|scraper|script|software|code|automated means)\b[\s\S]{0,240}"
    r"\b(?:access|monitor|copy|extract|use|collect|scrape|crawl)\b",
    re.I,
)
MODEL_TRAINING_ALLOWED = re.compile(
    r"\b(?:build models and use AI tools|building applications,\s*models)\b", re.I
)
NEGATED_MODEL_TRAINING_ALLOWED = re.compile(
    r"\b(?:may not|must not|do not|don't|cannot|can't|not allowed to|not permitted to|"
    r"prohibited from)\b[\s\S]{0,160}"
    r"\b(?:build models and use AI tools|building applications,\s*models)\b",
    re.I,
)
API_STORAGE_ALLOWED = re.compile(
    r"\b(?:keep your own records|store data locally for research and backtests)\b", re.I
)
NEGATED_API_STORAGE_ALLOWED = re.compile(
    r"\b(?:may not|must not|do not|don't|cannot|can't|not allowed to|not permitted to|"
    r"prohibited from)\b[\s\S]{0,160}"
    r"\b(?:keep your own records|store data locally for research and backtests)\b",
    re.I,
)
API_ACCESS_ALLOWED = re.compile(
    r"\bright to call the [A-Za-z0-9.-]+ API\b|\bcall(?:ing)? the [A-Za-z0-9.-]+ API\b", re.I
)
BULK_REDISTRIBUTION_PROHIBITED = re.compile(
    r"\bbulk redistribution\b[\s\S]{0,100}\bprohibit|"
    r"\bmay not\b[\s\S]{0,120}\b(?:resell|sublicense|publish as a dataset|share with third parties)\b", re.I
)
API_KEY_NONTRANSFERABLE = re.compile(
    r"\b(?:may not|must not|do not|not allowed to)\s+share your API key\b|"
    r"\bshare your API key\s*[:\-]\s*no\b|"
    r"\bAPI key\b[\s\S]{0,80}\bnon-transferable\b", re.I
)
PRIOR_WRITTEN_AUTHORIZATION = re.compile(
    r"\bother use\b[\s\S]{0,120}\bprohibited without prior written authorization\b", re.I
)
NON_BULK_USE = re.compile(r"\bnon[- ]bulk use\b", re.I)
LICENSED_DATA_TIER_CONDITION = re.compile(
    r"\bLicensed Data\b[\s\S]{0,220}\bUSD\s*39\b[\s\S]{0,220}\b(?:Caesars|bet365|Circa)\b", re.I
)
NFLVERSE_STATS_PLAYER_SOURCE_IDS = frozenset({
    "github:nflverse/nflverse-data:release:stats_player",
    "nflverse:nflverse-data:stats_player",
})
ATTRIBUTION = re.compile(r"\battribut(e|ion)\b", re.I)
# Upstream providers whose data terms a compilation cannot re-license.
THIRD_PARTY_UPSTREAMS = ("ESPN", "FotMob", "Soccerway", "Opta", "Sofascore", "Transfermarkt", "FBref",
                         "WhoScored", "Flashscore", "Understat", "football-data.co.uk", "Sportradar",
                         "StatsBomb", "Genius Sports")
OPEN_UPSTREAMS = ("OpenLigaDB", "openfootball", "fixturedownload.com", "Wikidata")


def _found(pattern: re.Pattern[str], text: str) -> str | None:
    m = pattern.search(text)
    if not m:
        return None
    return text[max(0, m.start() - 80): m.end() + 80].replace("\n", " ").strip()


def assess_source_rights(source_id: str, *, software_spdx: str | None, terms_text: str | None,
                         terms_url: str | None, robots_permitted: bool, assessed_at: datetime,
                         source_context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    text = terms_text or ""
    context = source_context if isinstance(source_context, Mapping) else {}
    matched_data_licenses = [label for label, pat in DATA_LICENSES if pat.search(text)]
    multiple_data_licenses = len(set(matched_data_licenses)) > 1
    data_label = matched_data_licenses[0] if len(set(matched_data_licenses)) == 1 else None
    non_commercial = bool(NON_COMMERCIAL.search(text)) or data_label == "CC-BY-NC"
    if non_commercial and data_label is None and not multiple_data_licenses:
        data_label = "CUSTOM_NON_COMMERCIAL"
    upstream = [u for u in THIRD_PARTY_UPSTREAMS if re.search(re.escape(u), text, re.I)]
    open_upstream = [u for u in OPEN_UPSTREAMS if re.search(re.escape(u), text, re.I)]
    software_only = (
        bool(software_spdx and SOFTWARE_LICENSES.match(software_spdx))
        and data_label is None and not multiple_data_licenses
    )
    unresolved_upstream = bool(upstream)
    training_blocked = bool(
        AI_TRAINING_PROHIBITED.search(text) or NEGATED_MODEL_TRAINING_ALLOWED.search(text)
    )
    storage_blocked = bool(NEGATED_API_STORAGE_ALLOWED.search(text))
    training_explicitly_allowed = bool(MODEL_TRAINING_ALLOWED.search(text)) and not training_blocked
    storage_explicitly_allowed = bool(API_STORAGE_ALLOWED.search(text)) and not storage_blocked
    api_access_explicitly_allowed = bool(API_ACCESS_ALLOWED.search(text))
    automated_blocked = bool(NO_SCRAPING.search(text) or AUTOMATED_EXTRACTION_PROHIBITED.search(text))
    bulk_redistribution_blocked = bool(BULK_REDISTRIBUTION_PROHIBITED.search(text))
    api_key_nontransferable = bool(API_KEY_NONTRANSFERABLE.search(text))
    prior_authorization_required = bool(PRIOR_WRITTEN_AUTHORIZATION.search(text))
    non_bulk_only = bool(NON_BULK_USE.search(text))
    licensed_data_tier_condition = bool(LICENSED_DATA_TIER_CONDITION.search(text))

    if multiple_data_licenses or data_label is None:
        storage = training = production = "UNRESOLVED"
    elif non_commercial:
        storage, training, production = "NON_COMMERCIAL_ONLY", "NON_COMMERCIAL_ONLY", "RESTRICTED_NON_COMMERCIAL"
    elif data_label == "ODbL-1.0" or data_label == "CC-BY-SA-4.0":
        storage, training, production = "YES", "YES", "SHARE_ALIKE_REVIEW_REQUIRED"
    else:
        storage, training, production = "YES", "YES", "YES_PENDING_INDEPENDENT_REVIEW"

    # Explicit source terms override generic license heuristics. This handles
    # API terms that grant model-building rights without a named data license,
    # and terms that expressly prohibit AI training or automated extraction.
    if (
        storage_explicitly_allowed
        and not training_blocked
        and not storage_blocked
        and not multiple_data_licenses
    ):
        storage = "YES"
    if training_blocked:
        storage = "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
        training = "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
        production = "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
    elif training_explicitly_allowed and not multiple_data_licenses:
        # Internal model-building permission does not grant production-use rights.
        training = "YES"
    if storage_blocked:
        storage = "NO_WITHOUT_EXPRESS_WRITTEN_PERMISSION"
    if prior_authorization_required:
        production = "NO_WITHOUT_PRIOR_WRITTEN_AUTHORIZATION"
    if unresolved_upstream and production.startswith("YES"):
        production = "UPSTREAM_RIGHTS_UNRESOLVED"
        training = "UPSTREAM_RIGHTS_UNRESOLVED"

    automated = "NO" if automated_blocked else (
        "YES" if api_access_explicitly_allowed or robots_permitted else "NO"
    )
    if automated_blocked or training_blocked:
        research_access = "TERMS_RESTRICTED"
    elif api_access_explicitly_allowed:
        research_access = "AUTHENTICATED_API_KEY_REQUIRED"
    else:
        research_access = "PUBLIC_NO_AUTH" if robots_permitted else "NOT_PERMITTED"

    restrictions = []
    licensed_data_context_evidence = None
    if multiple_data_licenses:
        restrictions.append("MULTIPLE_DATA_LICENSES_UNRESOLVED")
    if non_commercial:
        restrictions.append("NON_COMMERCIAL_ONLY")
    if data_label in {"ODbL-1.0", "CC-BY-SA-4.0"}:
        restrictions.append("SHARE_ALIKE_REVIEW_REQUIRED")
    if training_blocked:
        restrictions.append("AI_TRAINING_TESTING_BENCHMARKING_VALIDATION_PROHIBITED")
    if automated_blocked:
        restrictions.append("AUTOMATED_EXTRACTION_PROHIBITED")
    if bulk_redistribution_blocked:
        restrictions.append("BULK_REDISTRIBUTION_PROHIBITED")
    if api_key_nontransferable:
        restrictions.append("API_KEY_NONTRANSFERABLE")
    if prior_authorization_required:
        restrictions.append("PRIOR_WRITTEN_AUTHORIZATION_REQUIRED")
    if non_bulk_only:
        restrictions.append("NON_BULK_USE_ONLY")
    if licensed_data_tier_condition:
        books = context.get("books")
        normalized_books = {
            str(book).strip().casefold() for book in books
        } if isinstance(books, (list, tuple, set)) else set()
        licensed_books = {"caesars", "bet365", "circa"}
        licensed_books_in_scope = normalized_books & licensed_books
        licensed_data_context_evidence = {
            "books": sorted(normalized_books),
            "plan_price_usd": context.get("plan_price_usd"),
            "licensed_books_in_scope": sorted(licensed_books_in_scope),
        }
        if not normalized_books:
            restrictions.append("LICENSED_DATA_BOOK_SCOPE_UNVERIFIED")
            storage = "UNRESOLVED_LICENSED_DATA_SCOPE"
        elif licensed_books_in_scope:
            price = context.get("plan_price_usd")
            if not isinstance(price, (int, float)) or isinstance(price, bool):
                restrictions.append("LICENSED_DATA_PLAN_UNVERIFIED")
                storage = "UNRESOLVED_LICENSED_DATA_SCOPE"
            elif price < 39:
                restrictions.append("LICENSED_DATA_PLAN_MINIMUM_NOT_MET")
                storage = "UNRESOLVED_LICENSED_DATA_SCOPE"

    # The nflverse repository describes a majority-data licence policy, but
    # that statement alone does not establish the licence for the exact
    # stats_player release/build or clear its upstream rights. Require an
    # independently reviewed, release-bound receipt before permitting use.
    nflverse_stats_player = source_id.casefold() in NFLVERSE_STATS_PLAYER_SOURCE_IDS
    release_commit_sha = context.get("release_commit_sha")
    release_license_digest = context.get("release_license_evidence_sha256")
    source_review_receipt_digest = context.get("source_review_receipt_sha256")
    release_scope_verified = (
        context.get("release_specific_license_verified") is True
        and isinstance(release_commit_sha, str)
        and bool(re.fullmatch(r"[a-f0-9]{40}", release_commit_sha))
        and isinstance(release_license_digest, str)
        and bool(re.fullmatch(r"[a-f0-9]{64}", release_license_digest))
        and context.get("upstream_rights_cleared") is True
        and context.get("source_review_receipt_status") == "PASS"
        and isinstance(context.get("source_review_receipt_id"), str)
        and bool(context.get("source_review_receipt_id").strip())
        and isinstance(context.get("source_review_reviewer_identity"), str)
        and bool(context.get("source_review_reviewer_identity").strip())
        and isinstance(source_review_receipt_digest, str)
        and bool(re.fullmatch(r"[a-f0-9]{64}", source_review_receipt_digest))
        and not multiple_data_licenses
        and data_label is not None
    )
    release_scope_evidence = None
    if nflverse_stats_player:
        if not release_scope_verified:
            storage = training = production = "UNRESOLVED_RELEASE_SPECIFIC_LICENSE"
            unresolved_upstream = True
            restrictions.append("RELEASE_SPECIFIC_LICENSE_UNVERIFIED")
            release_scope_evidence = {
                "kind": "release_specific_license_scope",
                "status": "UNVERIFIED",
                "release_tag": "stats_player",
                "source_id": source_id,
            }
        else:
            unresolved_upstream = bool(upstream)
            release_scope_evidence = {
                "kind": "release_specific_license_scope",
                "status": "VERIFIED_BY_INDEPENDENT_RECEIPT",
                "release_tag": "stats_player",
                "source_id": source_id,
                "release_commit_sha": release_commit_sha,
                "release_license_evidence_sha256": release_license_digest,
                "source_review_receipt_id": context["source_review_receipt_id"],
                "source_review_reviewer_identity": context["source_review_reviewer_identity"],
                "source_review_receipt_sha256": source_review_receipt_digest,
            }

    evidence = []
    label_pattern = next((pat for label, pat in DATA_LICENSES if label == data_label), None)
    for label, pattern in (
        ("data_license", label_pattern),
        ("non_commercial", NON_COMMERCIAL),
        ("attribution", ATTRIBUTION),
        ("ai_training_prohibited", AI_TRAINING_PROHIBITED),
        ("model_training_not_allowed", NEGATED_MODEL_TRAINING_ALLOWED),
        ("model_training_allowed", MODEL_TRAINING_ALLOWED),
        ("automated_extraction_prohibited", AUTOMATED_EXTRACTION_PROHIBITED),
        ("storage_not_allowed", NEGATED_API_STORAGE_ALLOWED),
        ("storage_allowed", API_STORAGE_ALLOWED),
        ("bulk_redistribution_prohibited", BULK_REDISTRIBUTION_PROHIBITED),
        ("api_key_nontransferable", API_KEY_NONTRANSFERABLE),
        ("non_bulk_use_only", NON_BULK_USE),
        ("prior_written_authorization", PRIOR_WRITTEN_AUTHORIZATION),
        ("licensed_data_tier_condition", LICENSED_DATA_TIER_CONDITION),
    ):
        if pattern is not None and (snippet := _found(pattern, text)):
            evidence.append({"kind": label, "excerpt": snippet[:600]})
    if multiple_data_licenses:
        evidence.append({
            "kind": "multiple_data_license_candidates",
            "labels": sorted(set(matched_data_licenses)),
            "status": "UNRESOLVED",
        })
    if licensed_data_context_evidence is not None:
        evidence.append({"kind": "licensed_data_context", **licensed_data_context_evidence})
    if release_scope_evidence is not None:
        evidence.append(release_scope_evidence)
    record = {
        "source_id": source_id,
        "assessed_at": assessed_at.isoformat(),
        "terms_url": terms_url,
        "terms_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None,
        "software_license_spdx": software_spdx,
        "data_license_label": (
            "MULTIPLE_LICENSES_UNRESOLVED" if multiple_data_licenses else (data_label or "NONE_FOUND")
        ),
        "software_license_not_data_license": software_only,
        "research_access": research_access,
        "storage_permitted": storage,
        "automated_acquisition_permitted": automated,
        "model_training_permitted": training,
        "production_use_permitted": production,
        "attribution_required": (
            bool(ATTRIBUTION.search(text))
            or (data_label or "").startswith("CC-BY")
            or any(label.startswith("CC-BY") for label in matched_data_licenses)
        ),
        "commercial_restrictions": restrictions,
        "upstream_sources": upstream + open_upstream,
        "unresolved_upstream_rights": unresolved_upstream,
        "evidence": evidence,
        "review_status": "PENDING_INDEPENDENT_REVIEW",
        "production_use_authorized": False,
    }
    record["rights_id"] = sha256_json({k: record[k] for k in sorted(record) if k != "assessed_at"})
    return record

STORAGE_HOLD_RESTRICTIONS = frozenset({
    "LICENSED_DATA_BOOK_SCOPE_UNVERIFIED",
    "LICENSED_DATA_PLAN_UNVERIFIED",
    "LICENSED_DATA_PLAN_MINIMUM_NOT_MET",
    "MULTIPLE_DATA_LICENSES_UNRESOLVED",
    "RELEASE_SPECIFIC_LICENSE_UNVERIFIED",
})


def storage_status(rights: Mapping[str, Any] | None) -> str:
    """Document bodies are stored only when the source's terms clearly permit storage."""
    if rights:
        restrictions = rights.get("commercial_restrictions") or []
        if any(item in STORAGE_HOLD_RESTRICTIONS for item in restrictions):
            return "METADATA_ONLY_RIGHTS_UNRESOLVED"
    if rights and rights.get("storage_permitted") == "YES" and not rights.get("unresolved_upstream_rights"):
        return "STORAGE_PERMITTED"
    if rights and rights.get("storage_permitted") == "NON_COMMERCIAL_ONLY":
        return "METADATA_ONLY_NON_COMMERCIAL"
    return "METADATA_ONLY_RIGHTS_UNRESOLVED"


# Restrictions on redistribution or API-key transfer do not prohibit internal
# model training when the source terms explicitly grant that use. Every other
# restriction remains a hold until independently reviewed.
TRAINING_COMPATIBLE_RESTRICTIONS = frozenset({
    "BULK_REDISTRIBUTION_PROHIBITED",
    "API_KEY_NONTRANSFERABLE",
})


def training_permitted(rights: Mapping[str, Any] | None) -> bool:
    if not rights or rights.get("model_training_permitted") != "YES" or rights.get("unresolved_upstream_rights"):
        return False
    restrictions = rights.get("commercial_restrictions") or []
    return isinstance(restrictions, (list, tuple)) and all(
        item in TRAINING_COMPATIBLE_RESTRICTIONS for item in restrictions
    )
