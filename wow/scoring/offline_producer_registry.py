import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

# Render starts the service from ``artifacts/wow-engine`` while this canonical
# registry is stored at the repository root. Keep the root importable in that
# deployment layout as well as in local test runs.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from wow.governance.v17_evidence_verifier import (
    EvidenceVerificationReport,
    SourceProvenanceVerifier,
    verify_v17_producer_enrollment,
)
from wow.scoring.offline_calibrator_scorer import OfflineCalibratedPropScorer, Sport

DEFAULT_ENROLLMENT_MANIFEST = Path(
    "artifacts/offline_calibration/v17_producer_enrollment_v3_wow_hist_20261129_nba_nfl.json"
)
PRODUCER_ID = "wow_offline_calibrator_v3"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
CAN_EXECUTE = False


class V17OfflinePropProducerRegistry:
    """Read-only V17 producer registry for wow_offline_calibrator_v3 (can_execute=False)."""

    def __init__(
        self,
        repo_root: Path,
        manifest_path: Path = DEFAULT_ENROLLMENT_MANIFEST,
        verify_source_parquets: bool | None = None,
        source_provenance_verifier: SourceProvenanceVerifier | None = None,
    ):
        self.repo_root = repo_root
        self.manifest_path = manifest_path if manifest_path.is_absolute() else repo_root / manifest_path
        self.report = self.verify_enrollment(
            repo_root, manifest_path, verify_source_parquets, source_provenance_verifier
        )
        if not self.report.enrolled:
            raise RuntimeError(
                f"Producer '{PRODUCER_ID}' failed V17 enrollment ({self.report.status_code}): {self.report.errors}"
            )

        manifest = json.loads(self.manifest_path.read_text())
        artifact_paths: dict[Sport, Path] = {}
        for sport_key, entry in manifest["sports"].items():
            p = Path(entry["artifact_path"])
            artifact_paths[sport_key] = p if p.is_absolute() else self.repo_root / p  # type: ignore[index]
        self._scorer = OfflineCalibratedPropScorer(artifact_paths)

    @staticmethod
    def verify_enrollment(
        repo_root: Path,
        manifest_path: Path = DEFAULT_ENROLLMENT_MANIFEST,
        verify_source_parquets: bool | None = None,
        source_provenance_verifier: SourceProvenanceVerifier | None = None,
    ) -> EvidenceVerificationReport:
        manifest_path = manifest_path if manifest_path.is_absolute() else repo_root / manifest_path
        # Fail closed: Parquet + feeder-receipt verification is ON by default.
        # Env cannot silently skip; only an explicit False from isolated unit tests opts out.
        if verify_source_parquets is None:
            verify_source_parquets = True
        return verify_v17_producer_enrollment(
            manifest_path=manifest_path,
            repo_root=repo_root,
            expected_producer_id=PRODUCER_ID,
            verify_source_parquets=verify_source_parquets,
            source_provenance_verifier=source_provenance_verifier,
        )

    def score_prop_for_v17(
        self,
        sport: Sport,
        market: str,
        features: dict[str, float | int | bool | None],
        line: float,
        *,
        require_complete_features: bool = False,
    ) -> dict[str, Any]:
        scored = self._scorer.score_prop(
            sport=sport,
            market=market,
            features=features,
            line=line,
            require_complete_features=require_complete_features,
        )
        payload = asdict(scored)
        payload["producer_id"] = PRODUCER_ID
        payload["evidence_status"] = self.report.status_code
        payload["can_execute"] = False
        payload["terminal_authority"] = TERMINAL_AUTHORITY
        return payload
