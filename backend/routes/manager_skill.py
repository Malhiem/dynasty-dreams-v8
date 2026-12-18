"""Manager skill: results-independent measures of decisions (lineup efficiency, waiver value) with percentiles and badges.

Same visibility rules as ELO ratings: opted-out and sandbox leagues are not counted, a private league's teams are
visible to members only, and a user's public number may include private-league results without naming them.
"""
import re

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

from routes.ratings import _is_member, _optional_user, league_is_rated
from services.manager_skill import (MIN_ADDS_FOR_WAIVER, MIN_DAYS_FOR_SCORE, MIN_PICKS_FOR_DRAFT, MIN_TRADES_FOR_TRADE, badge_for,
                                    load_pools, percentile_of, team_skill)

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


def _percentile(value, pool, enough: bool):
    return percentile_of(value, pool) if enough else None


async def _measures(t: dict) -> dict:
    """All four measures with percentiles and badges; a measure under its minimum sample is provisional."""
    pools = await load_pools(_deps["db"])
    lineup_ok = t["days"] >= MIN_DAYS_FOR_SCORE and t["optimal"] > 0
    waiver_ok, draft_ok, trade_ok = t["adds"] >= MIN_ADDS_FOR_WAIVER, t["picks"] >= MIN_PICKS_FOR_DRAFT, t["trades"] >= MIN_TRADES_FOR_TRADE
    eff = round(t["actual"] / t["optimal"], 4) if t["optimal"] > 0 else None
    pct = {"lineup": _percentile(eff, pools["lineup"], lineup_ok), "waiver": _percentile(t["waiver"], pools["waiver"], waiver_ok),
           "draft": _percentile(t["draft"], pools["draft"], draft_ok), "trade": _percentile(t["trade"], pools["trade"], trade_ok)}
    return {
        "lineup_efficiency": eff, "left_on_bench": round(t["optimal"] - t["actual"], 2), "days_scored": t["days"],
        "lineup_percentile": pct["lineup"], "lineup_provisional": not lineup_ok,
        "waiver_value": round(t["waiver"], 2), "waiver_adds": t["adds"],
        "waiver_percentile": pct["waiver"], "waiver_provisional": not waiver_ok,
        "draft_value": round(t["draft"], 2), "draft_picks": t["picks"], "draft_pending": t["draft_pending"],
        "draft_percentile": pct["draft"], "draft_provisional": not draft_ok,
        "trade_value": round(t["trade"], 2), "trades_resolved": t["trades"], "trades_pending": t["trade_pending"],
        "trade_percentile": pct["trade"], "trade_provisional": not trade_ok,
        "badges": [b for k in ("lineup", "waiver", "draft", "trade") if (b := badge_for(k, pct[k]))],
        "min_days_for_score": MIN_DAYS_FOR_SCORE, "min_adds_for_waiver": MIN_ADDS_FOR_WAIVER,
        "min_picks_for_draft": MIN_PICKS_FOR_DRAFT, "min_trades_for_trade": MIN_TRADES_FOR_TRADE,
    }


def _totals(docs: list[dict]) -> dict:
    """Pool several teams' cached skill documents (points-weighted, not a mean of ratios)."""
    t = dict.fromkeys(("actual", "optimal", "days", "adds", "waiver", "picks", "draft", "draft_pending", "trades", "trade", "trade_pending"), 0)
    for d in docs:
        lu, wv, dr, tr = d.get("lineup") or {}, d.get("waiver") or {}, d.get("draft") or {}, d.get("trade") or {}
        t["actual"] += lu.get("actual", 0.0)
        t["optimal"] += lu.get("optimal", 0.0)
        t["days"] += lu.get("days_scored", 0)
        t["adds"] += wv.get("adds", 0)
        t["waiver"] += wv.get("value", 0.0)
        t["picks"] += dr.get("picks", 0)
        t["draft"] += dr.get("value", 0.0)
        t["draft_pending"] += dr.get("pending", 0)
        t["trades"] += tr.get("trades", 0)
        t["trade"] += tr.get("value", 0.0)
        t["trade_pending"] += tr.get("pending", 0)
    return t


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
    out = {"team_id": team_id, "team_name": team.get("name"), **await _measures(_totals([doc]))}
    if member:       # who was added, dropped, drafted or traded for is league-internal detail
        for key in ("waiver", "draft", "trade"):
            out[f"{key}_best"], out[f"{key}_worst"] = (doc.get(key) or {}).get("best", []), (doc.get(key) or {}).get("worst", [])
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
    docs, named = [], []
    for t in teams:
        league = leagues.get(t.get("league_id"))
        if not league_is_rated(league):
            continue
        doc = await team_skill(db, league, t)
        docs.append(doc)
        if own or not league.get("is_private"):
            named.append({"team_id": str(t["_id"]), "team_name": t.get("name"), "league_id": t["league_id"],
                          "lineup_efficiency": (doc.get("lineup") or {}).get("efficiency"),
                          "waiver_value": (doc.get("waiver") or {}).get("value", 0.0),
                          "draft_value": (doc.get("draft") or {}).get("value", 0.0), "trade_value": (doc.get("trade") or {}).get("value", 0.0)})
    return {"user_id": uid, "username": user.get("username"), **await _measures(_totals(docs)), "teams": named}
