"""Owner-designated canonical Supabase application database identity."""
from __future__ import annotations

# Owner-confirmed canonical production application database. Its legacy display
# name is informational and never determines environment role or authority.
CANONICAL_APPLICATION_DATABASE_PROJECT_REF = "iczfhsmjrrafhvcpmqhr"
CANONICAL_APPLICATION_DATABASE_PROJECT_NAME = "wow-engine-validation"

# Backward-compatible aliases. These do not certify release-control schema.
VALIDATION_DATABASE_PROJECT_REF = CANONICAL_APPLICATION_DATABASE_PROJECT_REF
VALIDATION_DATABASE_PROJECT_NAME = CANONICAL_APPLICATION_DATABASE_PROJECT_NAME

__all__ = [
    "CANONICAL_APPLICATION_DATABASE_PROJECT_NAME",
    "CANONICAL_APPLICATION_DATABASE_PROJECT_REF",
    "VALIDATION_DATABASE_PROJECT_NAME",
    "VALIDATION_DATABASE_PROJECT_REF",
]
