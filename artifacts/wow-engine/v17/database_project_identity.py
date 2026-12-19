"""Canonical Supabase project identity constants.

The connected application project is validation, not production. This module is
the single owner of that fact so release admission and runtime binding
attestation cannot invert each other when a production ref is later introduced.

It performs no I/O and grants no authority. ``can_execute`` is unrelated here.
"""
from __future__ import annotations

VALIDATION_DATABASE_PROJECT_REF = "iczfhsmjrrafhvcpmqhr"
VALIDATION_DATABASE_PROJECT_NAME = "wow-engine-validation"

__all__ = [
    "VALIDATION_DATABASE_PROJECT_NAME",
    "VALIDATION_DATABASE_PROJECT_REF",
]
