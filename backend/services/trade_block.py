"""Trade block rules: who may list what, and the league's salary-retention summary.

Listing is only ever for a team the caller owns (or co-owns). A commissioner or admin
gets no extra power here: commissioner mode does not change whose trade block you can edit.
"""
from bson import ObjectId
from fastapi import HTTPException

from routes.league_guards import require_league_member
from services.salary_policy import obligations


def _owns(team: dict, user: dict) -> bool:
    uid = str(user["_id"])
    return str(team.get("owner_id")) == uid or uid in {str(c) for c in (team.get("co_owner_ids") or [])}


def _object_id(value, what: str) -> ObjectId:
    try:
        return ObjectId(str(value))
    except Exception:
        raise HTTPException(status_code=400, detail=f"Invalid {what}")


async def listing_team(db, user: dict, league_id, team_id):
    """The (team, league_id) a listing is posted for. Raises unless the caller belongs to the league and owns the team.

    With only a league, the caller's own team there is used; with only a team, its league is used.
    """
    if league_id:
        await require_league_member(db, user, str(league_id))
    team = None
    if team_id:
        team = await db.teams.find_one({"_id": _object_id(team_id, "team ID")})
        if not team:
            raise HTTPException(status_code=404, detail="Team not found")
        if league_id and str(team.get("league_id")) != str(league_id):
            raise HTTPException(status_code=400, detail="Team does not belong to this league")
        league_id = str(team.get("league_id") or "") or league_id
        if league_id:
            await require_league_member(db, user, league_id)
    elif league_id:
        uid = user["_id"]
        team = await db.teams.find_one({"league_id": str(league_id), "$or": [
            {"owner_id": uid}, {"owner_id": str(uid)}, {"co_owner_ids": uid}, {"co_owner_ids": str(uid)}]})
        if not team:
            raise HTTPException(status_code=403, detail="You don't have a team in this league")
    if team is not None and not _owns(team, user):
        raise HTTPException(status_code=403, detail="Not your team")
    return team, league_id


async def check_asset_is_theirs(db, team: dict, *, player_id=None, pick_id=None, draft_only=False) -> None:
    """A team can only list what it owns right now: a player on its roster, a pick it holds."""
    if player_id and not draft_only and str(player_id) not in {str(p) for p in (team.get("roster") or [])}:
        raise HTTPException(status_code=400, detail="That player is not on your roster")
    if pick_id:
        pick = await db.draft_picks.find_one({"_id": _object_id(pick_id, "pick ID")})
        if not pick:
            raise HTTPException(status_code=404, detail="Pick not found")
        if str(pick.get("current_team_id")) != str(team["_id"]):
            raise HTTPException(status_code=400, detail="That pick is not owned by your team")


async def league_retention(db, league: dict) -> dict:
    """Each team's retention stance and the salary it has retained in trades, for the Trade Block's Retention tab.

    No cap, no salaries: a league without a salary cap gets no figures at all.
    """
    if not league.get("salary_cap_enabled"):
        return {"salary_cap_enabled": False, "teams": []}
    league_id = str(league["_id"])
    teams = await db.teams.find({"league_id": league_id}).to_list(200)
    names = {str(t["_id"]): t.get("name") for t in teams}
    rows = await obligations(db, league)
    player_ids = [ObjectId(r["player_id"]) for r in rows if ObjectId.is_valid(str(r.get("player_id")))]
    players = {str(p["_id"]): p async for p in db.players.find({"_id": {"$in": player_ids}}, {"name": 1, "position": 1})}
    by_team: dict = {}
    for r in rows:
        player = players.get(str(r.get("player_id"))) or {}
        by_team.setdefault(str(r.get("retainer_team_id")), []).append({
            "player_id": r.get("player_id"),
            "player_name": player.get("name") or r.get("player_name") or "Retained player",
            "position": player.get("position"),
            "pct": r.get("pct"),
            "amount": float(r.get("amount") or 0),
            "season_year": r.get("season_year") or r.get("year"),
            "traded_to_team_id": r.get("receiver_team_id"),
            "traded_to_team_name": names.get(str(r.get("receiver_team_id"))),
        })
    total_slots = min(3, int(league.get("salary_retention_slots", 3)))
    out = []
    for t in teams:
        tid = str(t["_id"])
        retained = sorted(by_team.get(tid, []), key=lambda e: -e["amount"])
        out.append({
            "team_id": tid,
            "team_name": t.get("name"),
            "owner_name": t.get("owner_name"),
            "preference": t.get("salary_retention_pref") or "no_preference",
            "slots_total": total_slots,
            "slots_used": len(retained),
            "retained_total": sum(e["amount"] for e in retained),
            "retained": retained,
        })
    # Teams that have retained salary first, biggest first; the rest by name.
    out.sort(key=lambda t: (-t["retained_total"], str(t["team_name"] or "")))
    return {"salary_cap_enabled": True, "retention_enabled": bool(league.get("salary_retention_enabled")), "teams": out}
