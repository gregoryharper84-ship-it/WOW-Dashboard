import subprocess
import unittest
from scripts import ci_source_partition as p

A, B, C = 'a'*40, 'b'*40, 'c'*40
NODES = [p.GSIS+'::'+p.GSIS_OLD, p.NFL+'::'+p.HOST,
         p.NFL+'::'+p.NFL_LIVE, p.PROPOSAL+'::'+p.PROP+'[MORE-MISS]',
         p.PROPOSAL+'::'+p.PROP+'[LESS-HIT]', 'test_nba.py::test_example']
FILES = [p.GSIS, p.NFL, p.PROPOSAL, 'test_nba.py']

class Tests(unittest.TestCase):
    def test_scope(self):
        self.assertEqual(p.select_mode(list(p.SAFE_EXACT), True), 'DETERMINISTIC_ONLY')
        for paths in ([], ['.github/workflows/wow-engine-verify.yml'], ['artifacts/wow-engine/requirements.txt'], ['../'+next(iter(p.SAFE_EXACT))]):
            self.assertEqual(p.select_mode(paths, True), 'FULL')
        self.assertEqual(p.select_mode(list(p.SAFE_EXACT)), 'FULL')

    def test_merge_proof(self):
        def read(args):
            if args[0] == 'rev-parse': return C.encode()
            if args[0] == 'rev-list': return f'{C} {A} {B}'.encode()
            return (next(iter(p.SAFE_EXACT))+'\0').encode()
        self.assertEqual(p.verified_mode('pull_request', A, B, C, read), 'DETERMINISTIC_ONLY')
        self.assertEqual(p.verified_mode('push', A, B, C, read), 'FULL')
        self.assertEqual(p.verified_mode('pull_request', B, A, C, read), 'FULL')
        self.assertEqual(p.verified_mode('pull_request', A, B, 'd'*40, read), 'FULL')
        self.assertEqual(p.verified_mode('pull_request', A, B, C, lambda _: b''), 'FULL')
        def timeout(_): raise subprocess.TimeoutExpired('git', 1)
        self.assertEqual(p.verified_mode('pull_request', A, B, C, timeout), 'FULL')

    def test_conservation(self):
        d,l = p.partition(NODES, FILES)
        self.assertEqual(set(d+l), set(NODES))
        self.assertEqual(len(l), 4)
        self.assertIn(p.NFL+'::'+p.HOST, d)
        self.assertFalse(set(d)&set(l))

    def test_followup(self):
        nodes = [NODES[0].replace(p.GSIS_OLD,p.GSIS_NEW), *NODES[1:], p.NFL+'::'+p.REGISTRY]
        self.assertIn(nodes[-1], p.partition(nodes, FILES)[0])

    def test_missing_or_unknown(self):
        for nodes in (NODES[1:], NODES[:-2]+NODES[-1:], NODES+[NODES[0]], NODES+[p.NFL+'::test_new'], NODES+['bad']):
            with self.assertRaises(ValueError): p.partition(nodes, FILES)

    def test_shard_without_live(self):
        self.assertEqual(p.partition([NODES[-1]], [FILES[-1]]), ([NODES[-1]], []))

    def test_unexpected(self):
        with self.assertRaises(ValueError): p.partition(NODES, [p.NFL, p.PROPOSAL])


def test_collection_with_repo_root_and_engine_invocation(tmp_path):
    import os
    import sys
    from pathlib import Path
    repo = tmp_path
    engine = repo / 'artifacts/wow-engine'
    (engine / 'scripts').mkdir(parents=True)
    (repo / 'pyproject.toml').write_text('[tool.pytest.ini_options]\naddopts = "-ra"\n')
    (engine / 'scripts/ci_source_partition.py').write_text(Path(p.__file__).read_text())
    (engine / p.GSIS).write_text(f'def {p.GSIS_NEW}():\n    raise AssertionError("INJECTED HTTP 502")\n')
    (engine / p.NFL).write_text(
        f'def {p.HOST}():\n    assert True\n\n'
        f'def {p.REGISTRY}():\n    assert True\n\n'
        f'def {p.NFL_LIVE}():\n    raise AssertionError("INJECTED HTTP 502")\n')
    (engine / p.PROPOSAL).write_text(
        'import pytest\n@pytest.mark.parametrize("direction,expected", [("MORE","MISS"),("LESS","HIT")])\n'
        f'def {p.PROP}(direction,expected):\n    raise AssertionError("INJECTED HTTP 502")\n')
    env = dict(os.environ, PYTHONPATH=str(engine), PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTEST_ADDOPTS='')
    files = [p.GSIS,p.NFL,p.PROPOSAL]
    for cwd, args, root in ((engine, files, []),
                            (repo, ['artifacts/wow-engine/'+f for f in files], []),
                            (engine, files, ['--rootdir=.'])):
        r = subprocess.run([sys.executable,'-m','pytest','-q','-p','scripts.ci_source_partition',*root,*args],
                           cwd=cwd,env=env,capture_output=True,text=True,timeout=30)
        assert r.returncode == 0, r.stdout+r.stderr
        assert '2 passed, 4 deselected' in r.stdout
        assert 'WOW_LIVE_SOURCE_NOT_REQUIRED_FOR_SCOPED_DIFF:' in r.stdout
    full = subprocess.run([sys.executable,'-m','pytest','-q',*files],cwd=engine,env=env,
                          capture_output=True,text=True,timeout=30)
    assert full.returncode == 1, full.stdout+full.stderr
    assert '4 failed, 2 passed' in full.stdout
