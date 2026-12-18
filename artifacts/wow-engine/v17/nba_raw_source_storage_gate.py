"""Opt-in flag shared by the raw NBA source storage hooks."""
from __future__ import annotations

import os
from typing import Mapping

RAW_SOURCE_STORAGE_ENABLED_ENV = "WOW_NBA_RAW_SOURCE_STORAGE_ENABLED"


def raw_source_storage_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the owner sets the flag to exactly ``true``."""
    env = os.environ if environ is None else environ
    return env.get(RAW_SOURCE_STORAGE_ENABLED_ENV) == "true"
