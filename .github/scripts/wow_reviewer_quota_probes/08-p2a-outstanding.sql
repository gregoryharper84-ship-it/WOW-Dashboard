-- P2a -- reserved_count must equal the outstanding RESERVED rows on EVERY
-- window after the backfill (auditor). One statement, so a concurrent commit
-- cannot make the two halves disagree. The fixture window also holds a RELEASED
-- and two COMPLETED rows, so exact equality also proves neither is still
-- counted as outstanding.
DO $$
DECLARE v_bad integer; v_bad_text text;
BEGIN
    SELECT count(*), string_agg(format('%s: %s vs %s', window_key, reserved_count, outstanding), '; ')
      INTO v_bad, v_bad_text
      FROM (SELECT w.window_key, w.reserved_count,
                   (SELECT count(*) FROM wow_reviewer_quota.reservation r
                     WHERE r.window_key = w.window_key AND r.state = 'RESERVED') AS outstanding
              FROM wow_reviewer_quota.quota_window w) s
     WHERE reserved_count <> outstanding;
    IF v_bad > 0 THEN
        RAISE EXCEPTION 'P2a FAILED: % window(s) still hold a reserved_count that is not their outstanding RESERVED rows: %', v_bad, v_bad_text;
    END IF;
    RAISE NOTICE 'P2a PASS: reserved_count == outstanding RESERVED on every window';
END $$;
