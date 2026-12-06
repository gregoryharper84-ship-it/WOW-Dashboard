# NBA TEAM_EVENT fixed-window empirical corpus (durable pin)

Authorized durable storage for the exact WOW-MTCE-001 frozen training corpus.

- File: `nba_team_event_fixed_window_2024_2026_settled.json`
- SHA-256: `b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e`
- Rows: 3970 settled games (seasons 2024–2026)
- Source: `wow-engine-validation.public.wow_nba_training_games`
- Provenance: Issue #433 comment 7444686798
- Branch: `data/nba-team-event-fixed-window-2024-2026` (not part of PR diffs)
- `can_execute=false`

Do not delete this branch. Independent training replay must retrieve this exact byte stream and verify the SHA-256 before fitting.
