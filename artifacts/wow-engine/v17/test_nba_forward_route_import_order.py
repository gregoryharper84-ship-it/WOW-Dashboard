"""Fresh-process regression for NBA forward-evidence route import ordering.

The production route must remain available regardless of whether its control
plane or the Fantasy Score bridge is imported first. This is an import-only
regression: no probability certification, market data, or wagers are involved.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "imports",
    [
        "from v17 import nba_prop_evidence_control_plane as nba\n"
        "from v17 import fantasy_score_pick_request_bridge\n"
        "assert callable(nba.install_nba_prop_forward_evidence_route)\n",
        "from v17 import fantasy_score_pick_request_bridge\n"
        "from v17 import nba_prop_evidence_control_plane as nba\n"
        "assert callable(nba.install_nba_prop_forward_evidence_route)\n",
    ],
)
def test_nba_forward_route_import_order_does_not_cycle(imports: str) -> None:
    engine_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", imports],
        cwd=engine_root,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
