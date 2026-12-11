"""Local manifest-based runner. Does not fit the underlying sporting model."""
import argparse
import json
from pathlib import Path
from rvi import INERT, audit, digest
from rvi_experiments import load_manifest, compare_calibrators, adaptive_platt
from rvi_role_training import run_role_training

def run(manifest, policy):
    rows, provenance = load_manifest(manifest)
    if set(policy) != {'min_events','gap_hours','shrinkage','replicates','seed','window_events'}:
        raise ValueError('EXACT_PREDECLARED_POLICY_REQUIRED')
    gate=audit(rows,min_events=policy['min_events'],gap_hours=policy['gap_hours'])
    if gate['errors']:
        return {**INERT,'status':'HELD','preflight':gate,'provenance':provenance,'policy_sha256':digest(policy)}
    static=compare_calibrators(rows,**{k:v for k,v in policy.items() if k!='window_events'})
    adaptive=adaptive_platt(rows,**{k:policy[k] for k in ('min_events','gap_hours','window_events')})
    return {**INERT,'status':'LOCAL_RESEARCH_ONLY_UNCERTIFIED','provenance':provenance,'policy_sha256':digest(policy),
            'static':static,'adaptive_prequential_separate':adaptive,'policy_precommit_independently_verified':False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest',type=Path);p.add_argument('policy',type=Path);p.add_argument('output',type=Path)
    p.add_argument('--role-training',action='store_true',help='offline exact half-line role challenger')
    a=p.parse_args()
    try:
        policy=json.loads(a.policy.read_bytes()); result=run_role_training(a.manifest,policy) if a.role_training else run(a.manifest,policy)
        # Exclusive creation prevents overwrites and stale receipt replacement.
        payload=json.dumps(result,allow_nan=False,sort_keys=True,indent=2)+'\n'
        with a.output.open('x',encoding='utf-8') as f:f.write(payload)
        return 2 if result['status'] in ('HELD','ROLE_INSUFFICIENT_EVENTS','ROLE_INSUFFICIENT_CLASSES') else 0
    except (OSError,KeyError,TypeError,ValueError,OverflowError) as e:
        print('RESEARCH_HELD:',e);return 2

if __name__=='__main__': raise SystemExit(main())
