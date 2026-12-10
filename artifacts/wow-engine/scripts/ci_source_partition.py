"""Narrow CI source isolation; no probability or release authorization.
Only an authenticated PR merge-tree diff confined to reviewed skill files may
omit the four network-dependent test cases from the required backend shard.
Dedicated live-PDF workflows remain unchanged. Unknown scope runs FULL.
"""
import os
import re
import subprocess
from pathlib import Path

SAFE_EXACT = frozenset({
    'artifacts/wow-engine/v17/skills/WOW_V17_DAILY_PICKS_SKILL_PACK.md',
    'artifacts/wow-engine/v17/skills/skill_manifest.json',
    'artifacts/wow-engine/tests/test_v17_daily_picks_coverage_contract.py',
})
GSIS = 'test_v17_nfl_atd_gsis_live_source.py'
NFL = 'test_v17_nfl_atd_nflcom_live_source.py'
PROPOSAL = 'test_v17_nfl_atd_official_proposals_live_source.py'
GSIS_OLD = 'test_actual_official_nfl_gsis_scoring_pdf_is_parsed_without_writes'
GSIS_NEW = 'test_actual_official_nflcom_car_phi_scoring_pdf_is_parsed_without_writes'
NFL_LIVE = 'test_real_nflcom_bears_falcons_pdf_scoring_identity_is_read_only'
HOST = 'test_nflcom_gamebook_host_allowlist_refuses_spoofed_origins'
REGISTRY = 'test_car_phi_registry_url_is_nflcom_gamecenter_identity'
PROP = 'test_all_five_real_official_scoring_candidates_without_persisting'
LIVE = {GSIS: {GSIS_OLD, GSIS_NEW}, NFL: {NFL_LIVE},
        PROPOSAL: {PROP+'[MORE-MISS]', PROP+'[LESS-HIT]'}}
LOCAL = {GSIS: set(), NFL: {HOST, REGISTRY}, PROPOSAL: set()}


def select_mode(paths, verified=False):
    return 'DETERMINISTIC_ONLY' if (verified and paths and all(p in SAFE_EXACT for p in paths)) else 'FULL'


def verified_mode(event, base, head, merge, read):
    """read executes local git only; prove the exact checked-out PR merge tree."""
    if event != 'pull_request' or not all(re.fullmatch(r'[0-9a-f]{40}', x or '') for x in (base, head, merge)):
        return 'FULL'
    try:
        if read(['rev-parse', 'HEAD']).strip() != merge.encode():
            return 'FULL'
        if read(['rev-list', '--parents', '-n', '1', 'HEAD']).split() != [x.encode() for x in (merge, base, head)]:
            return 'FULL'
        raw = read(['diff', '--name-only', '--no-renames', '-z', base, merge, '--'])
        if not raw.endswith(b'\0'):
            return 'FULL'
        paths = raw[:-1].decode('utf-8').split('\0')
        return select_mode(paths, verified=len(set(paths)) == len(paths))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 'FULL'


def partition(nodeids, expected_files):
    """Exact conservation within one shard; unknown mixed-file cases fail."""
    if len(set(nodeids)) != len(nodeids):
        raise ValueError('DUPLICATE_TEST_NODE')
    expected = set(expected_files) & LIVE.keys()
    found = {p: set() for p in expected}
    deterministic, live = [], []
    for node in nodeids:
        path, sep, name = node.partition('::')
        if not sep or not name:
            raise ValueError('INVALID_TEST_NODE')
        if path not in LIVE:
            deterministic.append(node)
            continue
        if path not in expected:
            raise ValueError('UNEXPECTED_LIVE_FILE')
        found[path].add(name)
        if name in LIVE[path]:
            live.append(node)
        elif name in LOCAL[path]:
            deterministic.append(node)
        else:
            raise ValueError('UNCLASSIFIED_LIVE_FILE_TEST:'+node)
    for path, names in found.items():
        if path == GSIS:
            valid = len(names) == 1 and names <= LIVE[path]
        elif path == NFL:
            valid = {HOST, NFL_LIVE} <= names <= (LIVE[path] | LOCAL[path])
        else:
            valid = names == LIVE[path]
        if not valid:
            raise ValueError('LIVE_TEST_INVENTORY_INCOMPLETE:'+path)
    return deterministic, live


def _engine_path(path, anchor):
    """Bind actual file identity to this engine, not pytest's rootdir string."""
    engine = Path(__file__).resolve().parents[1]
    return (anchor / Path(path)).resolve().relative_to(engine).as_posix()


def pytest_collection_modifyitems(config, items):
    """Normalize path identity without changing the original pytest node IDs."""
    expected = [_engine_path(p, config.invocation_params.dir) for p in config.args]
    canonical = []
    for item in items:
        _, sep, name = item.nodeid.partition('::')
        if not sep or not name:
            raise ValueError('INVALID_TEST_NODE')
        canonical.append(_engine_path(item.path, config.rootpath) + '::' + name)
    keep, removed = partition(canonical, expected)
    selected = set(removed)
    excluded = [item for item, key in zip(items, canonical) if key in selected]
    items[:] = [item for item, key in zip(items, canonical) if key not in selected]
    assert len(items) == len(keep)
    if excluded:
        config.hook.pytest_deselected(items=excluded)
        print('WOW_LIVE_SOURCE_NOT_REQUIRED_FOR_SCOPED_DIFF:' + ','.join(item.nodeid for item in excluded))


if __name__ == '__main__':
    print(verified_mode(os.getenv('GITHUB_EVENT_NAME'), os.getenv('WOW_BASE_SHA'),
                        os.getenv('WOW_HEAD_SHA'), os.getenv('GITHUB_SHA'),
                        lambda args: subprocess.check_output(['git', *args], timeout=20)))
