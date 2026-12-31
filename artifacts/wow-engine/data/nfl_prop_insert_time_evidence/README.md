# NFL props: can insert time prove a forecast was pregame? (#491)

Research only. The live rule, the quarantine and every threshold are unchanged.

**Question.** #3410 quarantined settled NFL props because their recorded lock is
earlier than their score. The collectors stamped the lock at run start; #3412
fixed new rows. Does the database hold better evidence for the old ones?

**`created_at` alone is not enough.** It defaults to PostgreSQL `now()`, the time
the transaction started, not when it committed. A privileged writer could also
supply any value. `track_commit_timestamp` is off, so commit times do not exist.

**Proposed rule.** `captured_at <= model_timestamp <= created_at < kickoff`, the
snapshot states the same kickoff, and transaction order backs it up: a write to
another table took a later transaction id and still began before kickoff. A row
written or edited after kickoff would carry a late id and fail.

**Result** (`report.json`, settled props):

| | Settled | Pass live rule | Added by proposed rule | Still fail |
|---|---|---|---|---|
| Anytime TD | 475 | 0 | 475 | 0 |
| Passing yards | 117 | 1 | 116 | 0 |
| Receiving yards | 445 | 7 | 437 | 1 |
| Rushing yards | 312 | 3 | 309 | 0 |
| All | 1,349 | 11 | 1,337 | 1 |

The one failure (Davante Adams receiving yards 62.5, `2026_02_NYG_LA`) has no
write to the other tables between its insert and kickoff.

**Leakage.** All 2,753 settled rows recompute from their stored snapshot alone
(largest difference 2.2e-16). No history holds the game itself or a game from the
same or a later week, and no snapshot was written after its prediction. Every
kickoff equals nflverse's.

**Limits, for the reviewer**
- The rule was designed after the outcomes were known. It uses only times and
  ids, never results, but that is still a reason for independent review.
- A witness proves the row had its transaction id before kickoff. It does not
  prove the commit. The closest insert was 176 seconds before kickoff; the API
  role's statement timeout is 8 seconds today, and its past value is not recorded.
- Someone with database owner rights could rewrite all of this. It is evidence
  against accident and ordinary error, not against a hostile administrator.
- `wow_agent_audit_events` has no immutability trigger. Rows out of step with
  transaction order are dropped as witnesses; none were.
- Passing the rule would say when a forecast was made, not that it is any good.
- NFL only. Quarantined MLB rows were not studied.

**Rerun.** Save the queries in
`scripts/nfl_prop_insert_time_evidence_export.sql` as JSON, then run
`python scripts/nfl_prop_insert_time_evidence_research.py <folder> --out <file>`.
The exports are not committed; `report.json` holds their SHA-256 values.
