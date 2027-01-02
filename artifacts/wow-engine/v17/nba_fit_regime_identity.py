"""Strict NBA artifact version -> fit regime, for scoring and acceptance (#1950).

``nba_fit_corpus_window.fit_regime_for_version`` returns None, meaning the
cumulative design, for any version it does not recognise. Scoring, acceptance
replay and hydration must reject such a version instead.

This parser is a separate module on purpose: ``nba_fit_corpus_window.py`` is in
the training-code hash that saved season-reset artifacts are bound to, so it
must not change. can_execute=False.
"""
from __future__ import annotations

import re
from typing import Any

from nba_fit_corpus_window import APPROVED_FIT_REGIMES, FitCorpusRegime

can_execute = False

_REGIMES = {regime.tag: regime for regime in APPROVED_FIT_REGIMES}
_VERSION = re.compile(
    r"NBA_TEAM_EVENT_LOGISTIC_V1_(?:(?P<tag>"
    + "|".join(map(re.escape, _REGIMES))
    + r")_)?[0-9]{8}T[0-9]{6}Z"
)


class NBAFitRegimeIdentityError(ValueError):
    """The artifact version does not name exactly one known NBA fit design."""

    code = "NBA_FIT_REGIME_UNRECOGNISED"

    def __init__(self) -> None:
        super().__init__(self.code)


def strict_fit_regime_for_version(version: Any) -> FitCorpusRegime | None:
    """The exact regime; None only for a genuine all-history NBA version."""
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        raise NBAFitRegimeIdentityError()
    return _REGIMES.get(match["tag"])
