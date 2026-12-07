from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

class OfflinePropScoreRequest(BaseModel):
    sport: Literal["nba", "nfl"]
    market: str
    line: float
    features: dict[str, float | int | bool | None] = Field(default_factory=dict)


def install_offline_prop_routes(
    app: FastAPI,
    *,
    auth_dependency: Any = None,
    repo_root: Path | None = None,
) -> None:
    """Register read-only V17 offline-calibrated prop routes (can_execute=False)."""
    if auth_dependency is None:
        raise ValueError("offline prop routes require Action authentication")
    deps = [Depends(auth_dependency) if callable(auth_dependency) else auth_dependency]
    route_kwargs = {"dependencies": deps}

    @app.get("/api/v17/offline-props/health", **route_kwargs)
    def get_offline_props_health() -> dict[str, Any]:
        from v17.team_event_bridge_runtime import offline_prop_producer_health

        return offline_prop_producer_health(repo_root=repo_root)

    @app.post("/api/v17/offline-props/score", **route_kwargs)
    def post_offline_props_score(req: OfflinePropScoreRequest) -> dict[str, Any]:
        from v17.team_event_bridge_runtime import score_offline_prop_via_v17

        try:
            return score_offline_prop_via_v17(
                sport=req.sport,
                market=req.market,
                features=req.features,
                line=req.line,
                repo_root=repo_root,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
