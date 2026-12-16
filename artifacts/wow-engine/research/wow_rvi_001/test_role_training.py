"""Synthetic structural fixtures; never evidence of sporting performance."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from rvi_role_training import ROLE_FIELDS,BASE,load_role_cohort,run_role_training

class RoleTrainingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.pre=[]; self.post=[]
        epoch=datetime(2026,10,1,tzinfo=timezone.utc)
        for i in range(18):
            start=epoch+timedelta(days=i)
            issued=start-timedelta(hours=2)
            row=dict(sport="NHL",league="NHL",season="2026-27",event_id=str(i),player_id="p",
                     stat="ASSISTS",period="FULL_GAME",settlement_rule="INCL_OT",side="OVER",line=0.5,
                     event_start_at=start.isoformat())
            fields={name:dict(value=0.5 if name in ("recent_hit_rate","linemate_finishing","opponent_penalty_kill") else 2,
                              observed_at=(issued-timedelta(minutes=2)).isoformat(),
                              available_at=(issued-timedelta(minutes=1)).isoformat(),receipt_id="fixture")
                    for name in BASE+ROLE_FIELDS[("NHL","ASSISTS")]}
            self.pre.append(dict(row,issued_at=issued.isoformat(),features=fields,
                                 active_roster_confirmed=True,source_conflict=False,power_play_unit="PP2"))
            self.post.append(dict(row,label_available_at=(start+timedelta(hours=4)).isoformat(),
                                  official_final_verified=True,settlement_status="FINAL",actual_value=i%2))
        self.policy=dict(cal_start=(epoch+timedelta(days=6,hours=-3)).isoformat(),
                         test_start=(epoch+timedelta(days=12,hours=-3)).isoformat(),
                         test_end=(epoch+timedelta(days=18)).isoformat(),gap_hours=1,min_events=3,
                         replicates=100,seed=7)
    def tearDown(self):
        self.tmp.cleanup()
    def manifest(self):
        m={"schema":"WOW_RVI_ROLE_COHORT_V1"}
        for name,rows in (("pregame",self.pre),("settlement",self.post)):
            raw=json.dumps(rows).encode()
            (self.root/(name+".json")).write_bytes(raw)
            m[name]=dict(path=name+".json",sha256=hashlib.sha256(raw).hexdigest(),
                         rights_scope="OFFLINE_RESEARCH_ALLOWED",rights_receipt_id="fixture",
                         source_attestation_id="fixture")
        path=self.root/"manifest.json";path.write_text(json.dumps(m));return path
    def test_fit_is_inert(self):
        result=run_role_training(self.manifest(),self.policy)
        self.assertEqual(result["status"],"OFFLINE_ROLE_COMPARISON_UNCERTIFIED")
        self.assertEqual(result["events_by_split"],dict(TRAIN=6,CAL=6,TEST=6))
        for field in ("can_execute","probability_publishable","model_certified","source_attestation_verified"):
            self.assertIs(result[field],False)
    def test_future_feature(self):
        self.pre[0]["features"]["power_play_minutes"]["available_at"]=self.pre[0]["event_start_at"]
        with self.assertRaisesRegex(ValueError,"ROLE_FEATURE_NOT_ASOF"):
            load_role_cohort(self.manifest(),self.policy)
    def test_zero_pp(self):
        self.pre[0]["power_play_unit"]="NONE"
        self.pre[0]["features"]["power_play_minutes"]["value"]=0
        self.assertEqual(len(load_role_cohort(self.manifest(),self.policy)[0]),18)
        self.pre[0]["features"]["power_play_minutes"]["value"]=1
        with self.assertRaisesRegex(ValueError,"ROLE_POWER_PLAY_CONFLICT"):
            load_role_cohort(self.manifest(),self.policy)
    def test_unmatched(self):
        self.post.pop()
        with self.assertRaisesRegex(ValueError,"ROLE_PREGAME_SETTLEMENT_COHORT_MISMATCH"):
            load_role_cohort(self.manifest(),self.policy)
    def test_rights(self):
        path=self.manifest(); m=json.loads(path.read_text())
        m["pregame"]["rights_scope"]="UNKNOWN";path.write_text(json.dumps(m))
        with self.assertRaisesRegex(ValueError,"ROLE_SOURCE_RIGHTS_OR_ATTESTATION_MISSING"):
            load_role_cohort(path,self.policy)
    def test_insufficient(self):
        self.policy["min_events"]=10
        self.assertEqual(run_role_training(self.manifest(),self.policy)["status"],"ROLE_INSUFFICIENT_EVENTS")
    def test_duplicate(self):
        self.pre.append(self.pre[0])
        with self.assertRaisesRegex(ValueError,"ROLE_DUPLICATE_THESIS"):
            load_role_cohort(self.manifest(),self.policy)
    def test_digest(self):
        path=self.manifest()
        (self.root/"pregame.json").write_text("[]")
        with self.assertRaisesRegex(ValueError,"DIGEST_MISMATCH"):
            load_role_cohort(path,self.policy)
    def test_void(self):
        self.post[0]["settlement_status"]="VOID"
        rows,meta=load_role_cohort(self.manifest(),self.policy)
        self.assertEqual(len(rows),17)
        self.assertEqual(meta["excluded"]["void"],1)
