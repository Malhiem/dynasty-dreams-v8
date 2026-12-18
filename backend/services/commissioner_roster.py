"""A commissioner acting on another team's roster (drop / add on the team's behalf).

Owners keep using the same roster routes unchanged. A league manager (commissioner, co-commissioner, league admin or
platform admin) may act on a team they do not own only by saying so (`as_commissioner`), and every such action is
recorded in the league activity feed and told to the team's owners. Commissioner mode never touches a trade block.
"""
from typing import Optional

from bson import ObjectId
from fastapi import HTTPException

from routes.league_guards import is_league_manager


async def acting_as_commissioner(db, user: dict, team: dict, as_commissioner: bool) -> bool:
    """False when the caller owns the team (the normal path); True when a league manager is acting on its behalf.

    Raises 403 for anyone else, and for a league manager who did not ask to act as commissioner.
    """
    if str(team.get("owner_id")) == str(user["_id"]):
        return False
    if as_commissioner:
        league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}) if ObjectId.is_valid(str(team.get("league_id"))) else None
        if league and is_league_manager(user, league):
            return True
    raise HTTPException(status_code=403, detail="Not your team")


async def tell_team_owners(create_notification, team: dict, actor: dict, title: str, body: str) -> None:
    """Best-effort in-app notice to the team's owner and co-owners (never the commissioner who acted)."""
    if not create_notification:
        return
    recipients = {str(x) for x in [team.get("owner_id"), *(team.get("co_owner_ids") or [])] if x}
    recipients.discard(str(actor["_id"]))
    from routes.notification_events import EVT_LEAGUE_ADMIN_ACTION
    for uid in recipients:
        try:
            await create_notification(uid, EVT_LEAGUE_ADMIN_ACTION, title, body, team.get("league_id"), "/roster")
        except Exception:
            pass


def activity_note(actor: dict, team: dict, verb: str, player_name: str) -> str:
    who = actor.get("name") or actor.get("username") or "Commissioner"
    return f"{who} (commissioner) {verb} {player_name} {'from' if verb == 'dropped' else 'to'} {team['name']}"


async def player_is_rostered(db, league_id: str, player_id: str) -> Optional[dict]:
    """The team in this league that already holds the player, if any (a commissioner add must be a free agent)."""
    return await db.teams.find_one({"league_id": str(league_id), "roster": player_id}, {"name": 1})
