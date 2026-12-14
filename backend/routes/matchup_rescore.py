"""Commissioner tools for closed weeks: re-score from the latest stats, and add
a scoring adjustment with a reason. See `services/matchup_rescore.py`."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Literal, Optional

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from services.standings_rank import uses_category_matchups

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


class RescoreWeekRequest(BaseModel):
    league_id: str
    week: int = Field(ge=1)


class ScoreAdjustmentRequest(BaseModel):
    # Points leagues: points added to each side.
    home_adjustment: float = Field(default=0, ge=-1000, le=1000)
    away_adjustment: float = Field(default=0, ge=-1000, le=1000)
    # Category leagues: stats added (or taken off) per side, and/or a category
    # winner assigned outright ("home", "away" or "tie"), leaving the stats as they are.
    category_stat_adjustments: Optional[Dict[str, Dict[str, float]]] = None      # {"home": {"goals": 2}, "away": {...}}
    category_winners: Optional[Dict[str, Literal["home", "away", "tie"]]] = None
    reason: str = Field(min_length=3, max_length=300)


async def _commissioner_league(request: Request, league_id: str) -> tuple:
    db = _deps["db"]
    user = await _deps["get_current_user"](request)
    if not ObjectId.is_valid(league_id):
        raise HTTPException(status_code=400, detail="Invalid league id")
    league = await db.leagues.find_one({"_id": ObjectId(league_id)})
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    if league["commissioner_id"] != user["_id"]:
        raise HTTPException(status_code=403, detail="Only the commissioner can change scores")
    return user, league


@router.post("/matchups/rescore-week")
async def rescore_week_route(input: RescoreWeekRequest, request: Request):
    """Recompute every closed matchup of a week from the current stats (and any
    adjustments). Results that flip update records, standings inputs, ELO and
    the next playoff slot, and tell both owners."""
    from services.matchup_rescore import rescore_week
    user, league = await _commissioner_league(request, input.league_id)
    results = await rescore_week(_deps["db"], league, input.week, actor=str(user["_id"]), reason="commissioner_rescore",
                                 notify=_deps.get("create_notification"), fallback_points=_deps.get("calculate_fantasy_points"))
    return {"week": input.week, "matchups": results,
            "changed": sum(1 for r in results if r.get("changed")),
            "results_changed": sum(1 for r in results if r.get("result_changed"))}


@router.post("/matchups/{matchup_id}/score-adjustment")
async def adjust_matchup_score(matchup_id: str, input: ScoreAdjustmentRequest, request: Request):
    """Set the commissioner's adjustment (points added to each side, replacing any
    earlier adjustment) for a closed matchup, with a reason. The matchup is
    re-scored at once, and the adjustment is kept through later NHL corrections."""
    from services.matchup_rescore import rescore_matchup
    db = _deps["db"]
    await _deps["get_current_user"](request)  # sign-in first: a signed-out caller learns nothing about matchup ids
    if not ObjectId.is_valid(matchup_id):
        raise HTTPException(status_code=400, detail="Invalid matchup id")
    m = await db.matchups.find_one({"_id": ObjectId(matchup_id)})
    if not m:
        raise HTTPException(status_code=404, detail="Matchup not found")
    user, league = await _commissioner_league(request, m["league_id"])
    if m.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Only a closed week can be adjusted; close the week first")
    is_categories = uses_category_matchups(league)
    has_cat = bool(input.category_stat_adjustments or input.category_winners)
    if is_categories and (input.home_adjustment or input.away_adjustment):
        raise HTTPException(status_code=400, detail="Category leagues are adjusted by category (stat adjustments or an assigned category winner), not by points")
    if not is_categories and has_cat:
        raise HTTPException(status_code=400, detail="Category adjustments only apply to category leagues")
    category_adjustments = None
    if is_categories:
        from routes.roto import DEFAULT_ROTO_CATEGORIES
        valid = set(league.get("roto_categories") or DEFAULT_ROTO_CATEGORIES)
        stats = input.category_stat_adjustments or {}
        if set(stats) - {"home", "away"}:
            raise HTTPException(status_code=400, detail="category_stat_adjustments sides must be 'home' and 'away'")
        used = {k for side in stats.values() for k in side} | set(input.category_winners or {})
        if used - valid:
            raise HTTPException(status_code=400, detail=f"Not a category in this league: {', '.join(sorted(used - valid))}")
        category_adjustments = {"stats": {sd: {k: v for k, v in (stats.get(sd) or {}).items() if v} for sd in ("home", "away")},
                                "winners": dict(input.category_winners or {})}
    if m.get("marked_by"):
        raise HTTPException(status_code=400, detail="This result was set by hand (mark-winner); change it there")
    now = datetime.now(timezone.utc)
    await db.matchups.update_one({"_id": m["_id"]}, {
        "$set": {"category_adjustments": category_adjustments} if is_categories else
                {"score_adjustments": {"home": input.home_adjustment, "away": input.away_adjustment}},
        "$push": {"adjustment_log": {"by": str(user["_id"]), "at": now.isoformat(), "reason": input.reason.strip(),
                                     **({"category_adjustments": category_adjustments} if is_categories else
                                        {"home": input.home_adjustment, "away": input.away_adjustment})}}})
    m = await db.matchups.find_one({"_id": m["_id"]})
    res = await rescore_matchup(db, league, m, actor=str(user["_id"]), reason=f"adjustment: {input.reason.strip()}",
                                notify=_deps.get("create_notification"), fallback_points=_deps.get("calculate_fantasy_points"))
    if res.get("blocked"):
        await db.matchups.update_one({"_id": m["_id"]}, {"$set": {
            "category_adjustments": m.get("category_adjustments")} if is_categories else {"score_adjustments": m.get("score_adjustments") or {}}})
        raise HTTPException(status_code=409, detail=res["blocked"])
    fresh = await db.matchups.find_one({"_id": m["_id"]})
    return {"matchup_id": matchup_id, "home_score": fresh.get("home_score"), "away_score": fresh.get("away_score"),
            "winner": fresh.get("winner"), "result_changed": bool(res.get("result_changed")),
            "category_results": fresh.get("category_results")}
