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
