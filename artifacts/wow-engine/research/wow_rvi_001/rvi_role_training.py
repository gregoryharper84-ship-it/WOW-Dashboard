"""Role/opportunity challenger for exact half-line player props, offline only.

Consumes normalized pregame and settlement source files; hashes and claim shape
are checked, but upstream authenticity, rights and timestamps still need independent
verification. No acquisition, registry writes, production score or promotion.
"""
import json
import math
from pathlib import Path
from collections import defaultdict
from datetime import timedelta

import numpy as np
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from rvi import INERT, digest, metrics, stamp
from rvi_experiments import checked_bytes, fit_calibrator, clustered_delta

ROLE_FIELDS = {
    ("NHL", "POINTS"): ("even_strength_minutes", "power_play_minutes", "linemate_shots",
        "linemate_finishing", "opponent_penalty_rate", "opponent_penalty_kill",
        "primary_assist_rate", "secondary_assist_rate", "rest_days"),
    ("NHL", "ASSISTS"): ("even_strength_minutes", "power_play_minutes", "linemate_shots",
        "linemate_finishing", "opponent_penalty_rate", "opponent_penalty_kill",
        "primary_assist_rate", "secondary_assist_rate", "rest_days"),
    ("NHL", "SHOTS_ON_GOAL"): ("shot_attempts", "unblocked_attempts", "on_net_conversion",
        "shots_per_60", "even_strength_minutes", "power_play_minutes",
        "opponent_shot_suppression", "rest_days"),
    ("NCAAB", "PRA"): ("expected_minutes", "two_point_attempts", "three_point_attempts",
        "free_throw_attempts", "rebound_chances", "potential_assists", "opponent_pace",
        "component_dependence"),
}
IDENTITY = ("sport", "league", "season", "event_id", "player_id", "stat",
            "period", "settlement_rule", "side", "line")
BASE = ("recent_hit_rate", "recent_games")


def finite(x):
    if isinstance(x, bool) or not isinstance(x, (float, int)) or not math.isfinite(x):
        raise ValueError("ROLE_NONFINITE_FEATURE")
    return float(x)


def identity(r):
    key = tuple(r[k] for k in IDENTITY)
    if not all(isinstance(x, str) and x.strip() for x in key[:-1]):
        raise ValueError("ROLE_IDENTITY_INVALID")
    line = finite(key[-1])
    if line < 0 or line % 1 != 0.5 or r["side"] not in ("OVER", "UNDER"):
        raise ValueError("ROLE_HALF_LINE_BINARY_ONLY")
    if r["period"] != "FULL_GAME":
        raise ValueError("ROLE_FULL_GAME_ONLY")
    return key[:-1] + (line,)


def load_role_cohort(manifest_path, policy):
    path = Path(manifest_path).resolve(strict=True)
    manifest = json.loads(path.read_bytes())
    if manifest.get("schema") != "WOW_RVI_ROLE_COHORT_V1":
        raise ValueError("ROLE_MANIFEST_SCHEMA")
    if set(policy) != {"cal_start", "test_start", "test_end", "gap_hours",
                       "min_events", "replicates", "seed"}:
        raise ValueError("ROLE_POLICY_INVALID")
    a,b,c = (stamp(policy[k]) for k in ("cal_start","test_start","test_end"))
    gap = finite(policy["gap_hours"])
    minimum = policy["min_events"]
    if not a < b < c or gap < 0 or type(minimum) is not int or minimum < 2:
        raise ValueError("ROLE_POLICY_INVALID")
    datasets = {}
    files = set()
    for kind in ("pregame", "settlement"):
        entry = manifest[kind]
        if (entry.get("rights_scope") != "OFFLINE_RESEARCH_ALLOWED"
                or not isinstance(entry.get("rights_receipt_id"), str)
                or not entry["rights_receipt_id"].strip()
                or not isinstance(entry.get("source_attestation_id"), str)
                or not entry["source_attestation_id"].strip()):
            raise ValueError("ROLE_SOURCE_RIGHTS_OR_ATTESTATION_MISSING")
        raw,h,f = checked_bytes(path.parent, entry)
        if f in files or f == path:
            raise ValueError("ROLE_SOURCE_DUPLICATE")
        files.add(f)
        rows = json.loads(raw)
        if not isinstance(rows,list) or not rows:
            raise ValueError("ROLE_COHORT_EMPTY")
        mapped = {}
        for row in rows:
            k = identity(row)
            if k in mapped:
                raise ValueError("ROLE_DUPLICATE_THESIS")
            mapped[k] = row
        datasets[kind] = (mapped,h)
    pre,post = (datasets[k][0] for k in ("pregame","settlement"))
    if pre.keys() != post.keys():
        raise ValueError("ROLE_PREGAME_SETTLEMENT_COHORT_MISMATCH")
    rows = []
    lanes = set()
    starts = {}
    exclusions = defaultdict(int)
    for key,r in pre.items():
        y = post[key]
        fields = ROLE_FIELDS.get((r["sport"],r["stat"]))
        if fields is None:
            raise ValueError("ROLE_UNSUPPORTED_ROUTE")
        lanes.add(key[:3]+key[5:])
        event = key[:4]
        start,issued = stamp(r["event_start_at"]),stamp(r["issued_at"])
        label = stamp(y["label_available_at"])
        if (stamp(y["event_start_at"]) != start or not issued < start <= label
                or (event in starts and starts[event] != start)):
            raise ValueError("ROLE_EVENT_OR_LABEL_CHRONOLOGY")
        starts[event] = start
        if (r.get("active_roster_confirmed") is not True or r.get("source_conflict") is not False
                or y.get("official_final_verified") is not True):
            raise ValueError("ROLE_ACTIVE_OR_FINAL_UNVERIFIED")
        if y.get("settlement_status") == "VOID":
            exclusions["void"] += 1
            continue
        if y.get("settlement_status") != "FINAL":
            raise ValueError("ROLE_UNRESOLVED_SETTLEMENT")
        actual = finite(y["actual_value"])
        if actual < 0 or actual != int(actual):
            raise ValueError("ROLE_ACTUAL_INVALID")
        feature_values = {}
        for name in BASE+fields:
            f = r["features"][name]
            if (not isinstance(f.get("receipt_id"),str) or not f["receipt_id"].strip()
                    or not stamp(f["observed_at"]) <= stamp(f["available_at"]) <= issued):
                raise ValueError("ROLE_FEATURE_NOT_ASOF")
            v = finite(f["value"])
            if name != "component_dependence" and v < 0:
                raise ValueError("ROLE_FEATURE_NEGATIVE")
            if name in ("recent_hit_rate","linemate_finishing","opponent_penalty_kill","on_net_conversion") and v > 1:
                raise ValueError("ROLE_RATE_INVALID")
            if name == "component_dependence" and not -1 <= v <= 1:
                raise ValueError("ROLE_DEPENDENCE_INVALID")
            feature_values[name] = v
        if feature_values["recent_games"] < 1 or feature_values["recent_games"] % 1:
            raise ValueError("ROLE_HISTORY_INVALID")
        if r["sport"] == "NHL":
            unit = r.get("power_play_unit")
            if unit not in ("PP1","PP2","NONE") or (unit=="NONE" and feature_values["power_play_minutes"] != 0):
                raise ValueError("ROLE_POWER_PLAY_CONFLICT")
        if start >= c:
            exclusions["outside_window"] += 1
            continue
        split = "TRAIN" if start < a else "CAL" if start < b else "TEST"
        left = None if split=="TRAIN" else a if split=="CAL" else b
        right = a if split=="TRAIN" else b if split=="CAL" else None
        if (left and issued < left) or (right and label+timedelta(hours=gap) >= right):
            exclusions["embargo"] += 1
            continue
        rows.append(dict(sport=r["sport"],league=r["league"],season=r["season"],event_id=r["event_id"],
                         split=split, issued_at=r["issued_at"], event_start_at=r["event_start_at"],
                         label_available_at=y["label_available_at"], contract_id=digest(key),
                         actual=int((actual > key[-1]) == (r["side"]=="OVER")),
                         values=feature_values))
    if len(lanes) != 1:
        raise ValueError("ROLE_MIXED_EXACT_LANES")
    # Keep all contracts of an event in one chronological split.
    counts = {s:len({(x["sport"],x["league"],x["season"],x["event_id"]) for x in rows if x["split"]==s})
              for s in ("TRAIN","CAL","TEST")}
    meta={**INERT,"source_sha256":{k:v[1] for k,v in datasets.items()},
          "policy_sha256":digest(policy),"events_by_split":counts,"excluded":dict(exclusions),
          "source_attestation_verified":False,"rights_independently_verified":False,
          "policy_precommit_independently_verified":False}
    if min(counts.values()) < minimum:
        return [],{**meta,"status":"ROLE_INSUFFICIENT_EVENTS"}
    for s in ("TRAIN","CAL"):
        if len({x["actual"] for x in rows if x["split"]==s})!=2:
            return [],{**meta,"status":"ROLE_INSUFFICIENT_CLASSES"}
    return rows,{**meta,"status":"ROLE_STRUCTURAL_COHORT_ONLY"}


def run_role_training(manifest_path, policy):
    rows,meta = load_role_cohort(manifest_path,policy)
    if not rows:
        return meta
    train,cal,test = ([x for x in rows if x["split"]==s] for s in ("TRAIN","CAL","TEST"))
    context=tuple(sorted(set(train[0]["values"])-set(BASE)))
    output=[]
    for names in (BASE,BASE+context):
        matrix=lambda part: np.array([[x["values"][k] for k in names] for x in part],dtype=float)
        model=make_pipeline(StandardScaler(),LogisticRegression(C=1.0,solver="lbfgs",max_iter=1000))
        model.fit(matrix(train),[x["actual"] for x in train])
        raw_cal=model.predict_proba(matrix(cal))[:,1]
        calibrator,params=fit_calibrator([{**x,"challenger":float(p)} for x,p in zip(cal,raw_cal)],
                                         "platt",min_events=policy["min_events"])
        scaler=model.named_steps["standardscaler"]
        logistic=model.named_steps["logisticregression"]
        output.append((calibrator(model.predict_proba(matrix(test))[:,1]),
                       digest({"names":names,"mean":scaler.mean_.tolist(),"scale":scaler.scale_.tolist(),
                               "coef":logistic.coef_.tolist(),"intercept":logistic.intercept_.tolist(),
                               "calibration":params})))
    scored=[{**x,"baseline":float(p),"candidate_score":float(q)} for x,p,q in zip(test,output[0][0],output[1][0])]
    base,cand=metrics(scored,"baseline"),metrics(scored,"candidate_score")
    return {**meta,"status":"OFFLINE_ROLE_COMPARISON_UNCERTIFIED","baseline":base,"challenger":cand,
            "baseline_fit_sha256":output[0][1],"challenger_fit_sha256":output[1][1],
            "delta_brier":cand["brier"]-base["brier"],"delta_log_loss":cand["log_loss"]-base["log_loss"],
            "clustered_delta_brier":clustered_delta(scored,replicates=policy["replicates"],seed=policy["seed"]),
            "selection_authorized":False}
