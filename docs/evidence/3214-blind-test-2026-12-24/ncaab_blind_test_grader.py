"""Grade the #3214 blind test. Read-only, can_execute=false.

Rule: reviewer comment 7919896805. Cohort and forecasts: option B, comment 7920558938 (latest capture saved
before 2026-12-21T16:37:53Z for each of the 137 listed games). Outcomes join to those frozen captures by event id.
Never use the probability columns of wow_v17_forward_evidence_graded here: it picks later captures.

Usage: python ncaab_blind_test_grader.py COHORT.json SETTLEMENTS.json BINS.json
SETTLEMENTS.json: [[official_event_id, outcome], ...] with outcome HOME, AWAY or VOID, from:
  select official_event_id, outcome from public.wow_v17_forward_evidence_settlements
  where sport = 'NCAAB' and league = 'NCAAB' and official_event_id = any(<the 137 ids>);
BINS.json: data/forward_bound_calibrators/ncaab_selected_wilson_lb_v1.json. The interval is written out here on
purpose, so the grade does not depend on the code under review.
"""
import hashlib, json, math, sys

ID_MD5, CAPTURE_MD5 = "df14fdfd4d748a414eba1e3922139c7e", "4de666ba200d95b7cbce0bbeef47ae88"
BINS_SHA256 = "37eea309af993a1cc34f993515ceea274762f3cb94c468ab07d6490cb13bf227"
CUTOFF, Z, MINIMUM_N, FLOOR, BIN_N = "2026-12-21T16:37:53", 1.64485362695147, 120, -0.03, 20


def md5(text):
    return hashlib.md5(text.encode()).hexdigest()


def wilson_upper(wins, n):
    p, d = wins / n, 1 + Z * Z / n
    return (p + Z * Z / (2 * n) + Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n))) / d


def grade(cohort, settlements, document):
    bins = document["bins"]
    rows = sorted(cohort["rows"])
    ids = [r[0] for r in rows]
    # Integrity first: a problem here stops the grade instead of producing a verdict.
    assert len(ids) == 137 == len(set(ids)) and md5(",".join(ids)) == ID_MD5, "COHORT_IDS_CHANGED"
    assert md5(",".join(f"{r[0]}:{r[1]}" for r in rows)) == CAPTURE_MD5, "CAPTURES_CHANGED"
    assert all(r[7][:19].replace(" ", "T") < CUTOFF for r in rows), "CAPTURE_AFTER_CUTOFF"
    assert document["bins_sha256"] == BINS_SHA256, "BINS_CHANGED"
    known = {}
    for event, outcome in settlements:
        assert event in set(ids), f"OUTCOME_OUTSIDE_COHORT:{event}"
        assert event not in known, f"DUPLICATE_OUTCOME:{event}"
        assert outcome in ("HOME", "AWAY", "VOID"), f"OUTCOME_INVALID:{event}:{outcome}"
        known[event] = outcome
    graded, mismatches, violations, containment = [], 0, 0, {}
    for event, _, start, home, away, side_stored, frozen_lower, _ in rows:
        side, p = ("HOME", home) if home >= away else ("AWAY", away)
        index, row = min(enumerate(bins), key=lambda item: (abs(item[1]["raw_mean"] - p), item[1]["bin_index"]))
        low, high, mean = row["wilson_lower"], row["wilson_upper"], row["raw_mean"]
        lower = min(low, p - max(0.0, mean - low))
        upper = max(high, min(1.0, p + max(0.0, high - mean)))
        mismatches += side != side_stored or abs(low - frozen_lower) > 1e-9
        violations += not lower <= p <= upper
        if known.get(event) in ("HOME", "AWAY"):
            graded.append((index, p, lower, known[event] == side, start[:10]))
    n = len(graded)
    void = sorted(e for e, o in known.items() if o == "VOID")
    missing = [e for e in ids if e not in known]
    result = {"cohort": 137, "settled": n, "void": void, "missing": missing,
              "stored_bound_mismatches": mismatches, "containment_violations": violations}
    if not n:
        return {**result, "verdict": "NOT_GRADED_YET"}
    wins = sum(g[3] for g in graded)
    gap = wins / n - sum(g[2] for g in graded) / n
    limit = gap - math.sqrt(math.log(20) / (2 * n))
    per_bin = []
    for index in range(len(bins)):
        part = [g for g in graded if g[0] == index]
        if part:
            k, w, mean_lower = len(part), sum(g[3] for g in part), sum(g[2] for g in part) / len(part)
            per_bin.append({"bin": index, "n": k, "wins": w, "mean_lower": round(mean_lower, 4),
                            "gap": round(w / k - mean_lower, 4), "wilson_upper": round(wilson_upper(w, k), 4),
                            "fails": k >= BIN_N and wilson_upper(w, k) < mean_lower})
    checks = {"settled_at_least_120": n >= MINIMUM_N, "gap_at_least_zero": gap >= 0,
              "hoeffding_limit_at_least_floor": limit >= FLOOR, "no_stored_bound_mismatch": mismatches == 0,
              "no_containment_violation": violations == 0, "no_failing_bin": not any(b["fails"] for b in per_bin)}
    dates = {}
    for g in graded:
        dates[g[4]] = dates.get(g[4], 0) + 1
    return {**result, "wins": wins, "hit_rate": wins / n, "mean_forecast": sum(g[1] for g in graded) / n, "gap": gap,
            "hoeffding_limit": limit, "brier_selected_side": sum((g[1] - g[3]) ** 2 for g in graded) / n,
            "dates": dates, "bins": per_bin, "checks": checks,
            "failed": [k for k, ok in checks.items() if not ok], "verdict": "PASS" if all(checks.values()) else "FAIL"}


if __name__ == "__main__":
    print(json.dumps(grade(*(json.load(open(path)) for path in sys.argv[1:4])), indent=1))
