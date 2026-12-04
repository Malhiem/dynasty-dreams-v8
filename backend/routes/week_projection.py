"""Projected vs actual points for a closed week. See `services/week_projection.py`."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from routes.league_guards import require_league_member

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


@router.get("/matchups/{league_id}/week-projection")
async def get_week_projection(league_id: str, week: int, request: Request):
    """Per-player and per-team projection for a finished week (any league member)."""
    db = _deps["db"]
    user = await _deps["get_current_user"](request)
    league = await require_league_member(db, user, league_id)
    if week < 1:
        raise HTTPException(status_code=400, detail="week must be 1 or more")
    from services.week_projection import week_projection
    return await week_projection(db, league, week)
