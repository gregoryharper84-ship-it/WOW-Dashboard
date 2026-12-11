"""Paired binary-score preservation diagnostics, not a promotion policy.

Bounds are lower estimates of a probability, not per-observation prediction
intervals. Observed rates versus mean bounds are descriptive and are not
coverage guarantees. Never synthesize a missing challenger bound.
"""
from collections import defaultdict
import math

from rvi import INERT


def _prob(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not 0 <= x <= 1:
        raise ValueError("INVALID_SCORE_OR_BOUND")
    return float(x)


def bound_report(rows, score_key, bound_key):
    groups = defaultdict(list)
    missing = 0
    for row in rows:
        p = _prob(row[score_key])
        if type(row["actual"]) is not int or row["actual"] not in (0, 1):
            raise ValueError("INVALID_BINARY_LABEL")
        b = row.get(bound_key)
        if b is None:
            missing += 1
            continue
        b = _prob(b)
        if b > p:
            raise ValueError("BOUND_EXCEEDS_POINT")
        groups[min(int(b * 10), 9)].append((b, row["actual"]))
    bins = []
    for k, values in sorted(groups.items()):
        n = len(values)
        mean_bound = sum(b for b, _ in values) / n
        observed = sum(y for _, y in values) / n
        bins.append(dict(bin=k, n=n, mean_bound=mean_bound, observed_rate=observed,
                         observed_minus_bound=observed-mean_bound))
    return dict(status="DESCRIPTIVE_ONLY" if bins else "NOT_EVALUATED",
                eligible=len(rows), scored=len(rows)-missing, missing=missing,
                bins=bins, confidence_coverage_verified=False)


def preservation_report(rows, *, candidate_key="candidate_score", candidate_bound_key=None):
    if not rows:
        raise ValueError("EMPTY_PAIRED_COHORT")
    counts = dict(both_correct=0, both_wrong=0, harmed=0, rescued=0, ties=0)
    harmed_ids = []
    n = len(rows)
    base_sum = cand_sum = actual_sum = 0.0
    for r in rows:
        b, c = _prob(r["baseline"]), _prob(r[candidate_key])
        y = r["actual"]
        if type(y) is not int or y not in (0, 1):
            raise ValueError("INVALID_BINARY_LABEL")
        base_sum += b
        cand_sum += c
        actual_sum += y
        if b == .5 or c == .5:
            counts["ties"] += 1
            continue
        a, z = (b > .5) == bool(y), (c > .5) == bool(y)
        label = "both_correct" if a and z else "both_wrong" if not a and not z else "harmed" if a else "rescued"
        counts[label] += 1
        if label == "harmed":
            harmed_ids.append([r[k] for k in ("sport","league","season","event_id","contract_id")])
    assert sum(counts.values()) == n
    result = dict(**INERT, status="PAIRED_DIAGNOSTIC_ONLY", n=n,
                  threshold=.5, ties_excluded_from_switch_counts=True,
                  counts=counts, harmed_contracts=harmed_ids,
                  baseline_bias=(base_sum-actual_sum)/n,
                  candidate_bias=(cand_sum-actual_sum)/n,
                  baseline_bounds=bound_report(rows,"baseline","baseline_lower_bound"),
                  candidate_bounds=bound_report(rows,candidate_key,candidate_bound_key)
                  if candidate_bound_key is not None else
                  dict(status="NOT_EVALUATED",eligible=n,scored=0,missing=n,bins=[],
                       confidence_coverage_verified=False))
    return result
