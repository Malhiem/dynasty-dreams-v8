"""Who is in a trade: the teams on each side of a two-team or multi-team trade, and the people who run them."""
from __future__ import annotations

from typing import Optional

from bson import ObjectId


def team_ids(trade: dict) -> list[str]:
    """Every team in the trade (proposer first)."""
    parties = trade.get("parties") or []
    if parties:
        return [p["team_id"] for p in parties if p.get("team_id")]
    return [t for t in (trade.get("proposer_team_id"), trade.get("target_team_id")) if t]


def owner_ids_of(team: dict) -> list[str]:
    return [u for u in [team.get("owner_id"), *(team.get("co_owner_ids") or [])] if u]


async def teams(db, trade: dict) -> list[dict]:
    oids = [ObjectId(t) for t in team_ids(trade) if ObjectId.is_valid(str(t))]
    found = {str(t["_id"]): t async for t in db.teams.find({"_id": {"$in": oids}})}
    return [found[t] for t in team_ids(trade) if t in found]


async def team_of_user(db, trade: dict, user: dict) -> Optional[dict]:
    """The trade's team this user owns or co-owns, or None when the user is not a party."""
    uid = str(user["_id"])
    return next((t for t in await teams(db, trade) if uid in {str(u) for u in owner_ids_of(t)}), None)


async def user_ids(db, trade: dict) -> list[str]:
    """Owners and co-owners of every team in the trade."""
    return list(dict.fromkeys(u for t in await teams(db, trade) for u in owner_ids_of(t)))
