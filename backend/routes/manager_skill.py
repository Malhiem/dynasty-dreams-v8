"""Manager skill: results-independent measures of decisions (lineup efficiency first).

Same visibility rules as ELO ratings: opted-out and sandbox leagues are not counted, a private league's teams are
visible to members only, and a user's public number may include private-league results without naming them.
"""
from datetime import date, datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

from routes.ratings import _is_member, _optional_user, league_is_rated
from services.lineup_efficiency import team_lineup_efficiency

router = APIRouter()
_deps: dict = {}

MIN_DAYS_FOR_SCORE = 10   # fewer scored days than this is "provisional" - too noisy to rank anyone


def setup(deps: dict) -> None:
    _deps.update(deps)


def _season_range(league: dict) -> tuple:
    raw = league.get("season_start_date")
    try:
        start = date.fromisoformat(str(raw).split("T")[0])
    except (TypeError, ValueError):
        start = date(2025, 10, 7)
    return start, datetime.now(timezone.utc).date()


def _provisional(summary: dict) -> dict:
    return {**summary, "provisional": summary["days_scored"] < MIN_DAYS_FOR_SCORE}


@router.get("/teams/{team_id}/lineup-efficiency")
async def team_efficiency(team_id: str, request: Request):
    db = _deps["db"]
    team = await db.teams.find_one({"_id": _deps["_safe_object_id"](team_id, "team_id")}, {"league_id": 1, "name": 1})
    league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}) if team and team.get("league_id") else None
    if not team or not league or not league_is_rated(league):
        raise HTTPException(status_code=404, detail="Team not found")
    if league.get("is_private") and not await _is_member(await _optional_user(request), team["league_id"]):
        raise HTTPException(status_code=404, detail="Team not found")
    start, end = _season_range(league)
    return {"team_id": team_id, "team_name": team.get("name"),
            **_provisional(await team_lineup_efficiency(db, league, team_id, start, end))}


@router.get("/u/{username}/manager-skill")
async def user_manager_skill(username: str, request: Request):
    """Lineup efficiency pooled over the user's teams in leagues that count (points-weighted, not a mean of ratios)."""
    import re
    db = _deps["db"]
    user = await db.users.find_one({"username": {"$regex": f"^{re.escape(username.strip())}$", "$options": "i"}})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    uid = str(user["_id"])
    viewer = await _optional_user(request)
    own = bool(viewer) and str(viewer["_id"]) == uid
    teams = await db.teams.find({"owner_id": uid}, {"league_id": 1, "name": 1}).to_list(50)
    leagues = {str(l["_id"]): l async for l in db.leagues.find(
        {"_id": {"$in": [ObjectId(t["league_id"]) for t in teams if t.get("league_id")]}})}
    actual = optimal = 0.0
    days = 0
    named = []
    for t in teams:
        league = leagues.get(t.get("league_id"))
        if not league_is_rated(league):
            continue
        start, end = _season_range(league)
        s = await team_lineup_efficiency(db, league, str(t["_id"]), start, end)
        actual += s["actual"]
        optimal += s["optimal"]
        days += s["days_scored"]
        if own or not league.get("is_private"):
            named.append({"team_id": str(t["_id"]), "team_name": t.get("name"), "league_id": t["league_id"],
                          "efficiency": s["efficiency"], "days_scored": s["days_scored"]})
    return {
        "user_id": uid, "username": user.get("username"),
        "lineup_efficiency": round(actual / optimal, 4) if optimal > 0 else None,
        "left_on_bench": round(optimal - actual, 2), "days_scored": days,
        "provisional": days < MIN_DAYS_FOR_SCORE, "min_days_for_score": MIN_DAYS_FOR_SCORE,
        "teams": named,
    }
