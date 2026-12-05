import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "v17" / "skills"
DAILY = SKILLS / "WOW_V17_DAILY_PICKS_SKILL_PACK.md"
MANIFEST = SKILLS / "skill_manifest.json"


def test_daily_picks_requires_all_sports_slate_and_coverage_ledger():
    text = DAILY.read_text()
    required = (
        "mandatory all-sports recommendation contract",
        "runLlpV17FullSlate",
        "readLlpV17FullSlateRows",
        "WOW_V17_BEST_PROPS_SKILL.md",
        "props and moneylines were dispatched independently",
        "every configured sport appears exactly once",
        "The board may be called **COMPLETE** only when",
        "ACTION_NOT_AVAILABLE_IN_THIS_RUNTIME",
        "V17_TERMINAL_REDUCER",
        "can_execute=false",
    )
    for token in required:
        assert token in text


def test_skill_manifest_pins_all_sports_non_regression_invariants():
    manifest = json.loads(MANIFEST.read_text())
    invariants = manifest["invariants"]
    assert invariants["all_sports_requests_require_reconciled_slate_manifest"] is True
    assert invariants["props_and_moneylines_dispatch_independently"] is True
    assert invariants["partial_or_unavailable_coverage_must_be_explicit"] is True
    assert invariants["no_certified_pick_without_governed_receipt_and_terminal"] is True
