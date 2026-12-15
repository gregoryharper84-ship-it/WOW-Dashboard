"""Static-row Supabase double shared by the forward-evidence gate tests.

A read ordered by a unique key pages like PostgREST: at most 1,000 rows per
response, continued with ``gt`` on that key. Any other read returns the data as
given. Filters on content are ignored, so callers pass only the rows they mean.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace

RESPONSE_CAP = 1000


class StaticQuery:
    def __init__(self, rows=None, error=None):
        self.rows, self.error = rows, error
        self.key = self.after = None

    def select(self, *_a):
        return self

    def eq(self, *_a):
        return self

    def limit(self, *_a):
        return self

    def order(self, key):
        self.key = key
        return self

    def gt(self, _key, value):
        self.after = value
        return self

    def execute(self):
        if self.error:
            raise self.error
        rows = copy.deepcopy(self.rows)
        if self.key is not None:
            rows = [{self.key: f"{i:08d}", **row} for i, row in enumerate(rows)]
            rows = sorted((r for r in rows if self.after is None or r[self.key] > self.after),
                          key=lambda r: r[self.key])[:RESPONSE_CAP]
        return SimpleNamespace(data=rows)
