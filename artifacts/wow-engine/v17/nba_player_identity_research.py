"""Research-only NBA player identity resolution by official person id.

A verified alias is accepted only when the frozen registry stored that display
name with the same official id. Unknown and ambiguous names are rejected.
There is no league-cohort fallback.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Mapping

CAN_EXECUTE = False
REGISTRY_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "nba_current_evidence_prop_challenger"
    / "identity_registry.json"
)
_PERSON = re.compile(r"^(?:nba:)?([1-9][0-9]{0,11})$")
_TEAM_TAG = re.compile(r"\s*\([A-Za-z]{2,3}\)\s*$")


class NBAPlayerIdentityError(ValueError):
    """Typed identity hold. The message is the blocker code."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def normalize_person_id(value: Any) -> str:
    match = _PERSON.fullmatch(str(value or "").strip())
    if match is None:
        raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_UNRESOLVED", "official person id is missing or invalid")
    return match.group(1)


def identity_key(name: Any) -> str:
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _TEAM_TAG.sub("", text.strip())
    text = re.sub(r"[^A-Za-z0-9]+", "", text).casefold()
    if not text:
        raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_UNRESOLVED", "player name is empty")
    return text


def load_identity_registry(path: Path | None = None) -> dict[str, Any]:
    payload = json.loads((path or REGISTRY_PATH).read_text())
    if payload.get("schema") != "NBA_PLAYER_IDENTITY_REGISTRY_V1" or payload.get("can_execute") is not False:
        raise NBAPlayerIdentityError("NBA_IDENTITY_REGISTRY_INVALID")
    players = payload.get("players")
    if not isinstance(players, Mapping) or not players:
        raise NBAPlayerIdentityError("NBA_IDENTITY_REGISTRY_INVALID")
    return payload


def _index(registry: Mapping[str, Any]) -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for person_id, row in registry["players"].items():
        names = [row.get("official_name"), *(row.get("verified_aliases") or ())]
        for name in names:
            index.setdefault(identity_key(name), set()).add(str(person_id))
    return index


def resolve_player_identity(
    *,
    player_name: Any = None,
    player_id: Any = None,
    registry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve one official player. Ambiguous or conflicting identity holds."""
    catalog = registry or load_identity_registry()
    players = catalog["players"]
    resolved_id = None
    if player_id not in (None, ""):
        resolved_id = normalize_person_id(player_id)
        if resolved_id not in players:
            raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_UNRESOLVED", "official person id is not in the registry")

    name_ids: set[str] = set()
    if player_name not in (None, ""):
        name_ids = set(_index(catalog).get(identity_key(player_name), ()))
        if not name_ids:
            raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_UNRESOLVED", "player name is not a verified identity")
        if len(name_ids) > 1:
            raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_AMBIGUOUS", "player name matches more than one official id")

    if resolved_id is None:
        if len(name_ids) != 1:
            raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_UNRESOLVED", "player id and verified name are both required to be unique")
        resolved_id = next(iter(name_ids))
    elif name_ids and resolved_id not in name_ids:
        raise NBAPlayerIdentityError("PROP_PLAYER_IDENTITY_CONFLICT", "player name and official id identify different players")

    row = players[resolved_id]
    return {
        "nba_person_id": resolved_id,
        "official_name": row["official_name"],
        "verified_aliases": list(row.get("verified_aliases") or ()),
        "identity_source": "NBA_PLAYER_IDENTITY_REGISTRY_V1",
        "can_execute": False,
    }
