"""Manager skill: results-independent measures of decisions (lineup efficiency, waiver value) with percentiles and badges.

Same visibility rules as ELO ratings: opted-out and sandbox leagues are not counted, a private league's teams are
visible to members only, and a user's public number may include private-league results without naming them.
"""
import re

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

from routes.ratings import _is_member, _optional_user, league_is_rated
from services.manager_skill import (MIN_ADDS_FOR_WAIVER, MIN_DAYS_FOR_SCORE, badge_for, load_pools, percentile_of,
                                    team_skill)

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


async def _measures(actual: float, optimal: float, days: int, adds: int, waiver_value: float) -> dict:
    """Lineup + waiver block with percentiles and badges; a measure under its minimum sample is provisional."""
    pools = await load_pools(_deps["db"])
    lineup_ok, waiver_ok = days >= MIN_DAYS_FOR_SCORE and optimal > 0, adds >= MIN_ADDS_FOR_WAIVER
    eff = round(actual / optimal, 4) if optimal > 0 else None
    lineup_pct = percentile_of(eff, pools["lineup"]) if lineup_ok else None
    waiver_pct = percentile_of(waiver_value, pools["waiver"]) if waiver_ok else None
    return {
        "lineup_efficiency": eff, "left_on_bench": round(optimal - actual, 2), "days_scored": days,
        "lineup_percentile": lineup_pct, "lineup_provisional": not lineup_ok,
        "waiver_value": round(waiver_value, 2), "waiver_adds": adds,
        "waiver_percentile": waiver_pct, "waiver_provisional": not waiver_ok,
        "badges": [b for b in (badge_for("lineup", lineup_pct), badge_for("waiver", waiver_pct)) if b],
        "min_days_for_score": MIN_DAYS_FOR_SCORE, "min_adds_for_waiver": MIN_ADDS_FOR_WAIVER,
    }


def _block(doc: dict) -> tuple:
    lu, wv = doc.get("lineup") or {}, doc.get("waiver") or {}
    return (lu.get("actual", 0.0), lu.get("optimal", 0.0), lu.get("days_scored", 0), wv.get("adds", 0), wv.get("value", 0.0))


@router.get("/teams/{team_id}/manager-skill")
async def team_manager_skill(team_id: str, request: Request):
    db = _deps["db"]
    team = await db.teams.find_one({"_id": _deps["_safe_object_id"](team_id, "team_id")})
    league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}) if team and team.get("league_id") else None
    if not team or not league or not league_is_rated(league):
        raise HTTPException(status_code=404, detail="Team not found")
    member = await _is_member(await _optional_user(request), team["league_id"])
    if league.get("is_private") and not member:
        raise HTTPException(status_code=404, detail="Team not found")
    doc = await team_skill(db, league, team)
    out = {"team_id": team_id, "team_name": team.get("name"), **await _measures(*_block(doc))}
    if member:       # which players were added and dropped is league-internal detail
        out["best_adds"], out["worst_adds"] = (doc.get("waiver") or {}).get("best", []), (doc.get("waiver") or {}).get("worst", [])
    return out


@router.get("/u/{username}/manager-skill")
async def user_manager_skill(username: str, request: Request):
    """The user's teams pooled (points-weighted, not a mean of ratios), compared with every qualifying team."""
    db = _deps["db"]
    user = await db.users.find_one({"username": {"$regex": f"^{re.escape(username.strip())}$", "$options": "i"}})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    uid = str(user["_id"])
    viewer = await _optional_user(request)
    own = bool(viewer) and str(viewer["_id"]) == uid
    teams = await db.teams.find({"owner_id": uid}).to_list(50)
    leagues = {str(l["_id"]): l async for l in db.leagues.find(
        {"_id": {"$in": [ObjectId(t["league_id"]) for t in teams if t.get("league_id")]}})}
    totals = [0.0, 0.0, 0, 0, 0.0]
    named = []
    for t in teams:
        league = leagues.get(t.get("league_id"))
        if not league_is_rated(league):
            continue
        doc = await team_skill(db, league, t)
        block = _block(doc)
        totals = [a + b for a, b in zip(totals, block)]
        if own or not league.get("is_private"):
            named.append({"team_id": str(t["_id"]), "team_name": t.get("name"), "league_id": t["league_id"],
                          "lineup_efficiency": (doc.get("lineup") or {}).get("efficiency"), "waiver_value": block[4]})
    return {"user_id": uid, "username": user.get("username"), **await _measures(*totals), "teams": named}
