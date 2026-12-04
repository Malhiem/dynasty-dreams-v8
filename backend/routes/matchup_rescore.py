"""Commissioner tools for closed weeks: re-score from the latest stats, and add
a scoring adjustment with a reason. See `services/matchup_rescore.py`."""
from __future__ import annotations

from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


class RescoreWeekRequest(BaseModel):
    league_id: str
    week: int = Field(ge=1)


class ScoreAdjustmentRequest(BaseModel):
    home_adjustment: float = Field(default=0, ge=-1000, le=1000)
    away_adjustment: float = Field(default=0, ge=-1000, le=1000)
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
    if not ObjectId.is_valid(matchup_id):
        raise HTTPException(status_code=400, detail="Invalid matchup id")
    m = await db.matchups.find_one({"_id": ObjectId(matchup_id)})
    if not m:
        raise HTTPException(status_code=404, detail="Matchup not found")
    user, league = await _commissioner_league(request, m["league_id"])
    if m.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Only a closed week can be adjusted; close the week first")
    if league.get("scoring_format") == "h2h-categories":
        raise HTTPException(status_code=400, detail="Category leagues are decided on stats, not points, so scores cannot be adjusted")
    if m.get("marked_by"):
        raise HTTPException(status_code=400, detail="This result was set by hand (mark-winner); change it there")
    now = datetime.now(timezone.utc)
    await db.matchups.update_one({"_id": m["_id"]}, {
        "$set": {"score_adjustments": {"home": input.home_adjustment, "away": input.away_adjustment}},
        "$push": {"adjustment_log": {"by": str(user["_id"]), "at": now.isoformat(), "reason": input.reason.strip(),
                                     "home": input.home_adjustment, "away": input.away_adjustment}}})
    m = await db.matchups.find_one({"_id": m["_id"]})
    res = await rescore_matchup(db, league, m, actor=str(user["_id"]), reason=f"adjustment: {input.reason.strip()}",
                                notify=_deps.get("create_notification"), fallback_points=_deps.get("calculate_fantasy_points"))
    if res.get("blocked"):
        await db.matchups.update_one({"_id": m["_id"]}, {"$set": {"score_adjustments": m.get("score_adjustments") or {}}})
        raise HTTPException(status_code=409, detail=res["blocked"])
    fresh = await db.matchups.find_one({"_id": m["_id"]})
    return {"matchup_id": matchup_id, "home_score": fresh.get("home_score"), "away_score": fresh.get("away_score"),
            "winner": fresh.get("winner"), "result_changed": bool(res.get("result_changed"))}
