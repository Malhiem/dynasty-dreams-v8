"""Cancelling a trade that is in its processing window takes every team in it.

While a trade is `proposed` only the proposer can cancel it, immediately (routes/trades.py). Once it is `pending`
(everyone accepted, league review running) each team in the trade can ask to cancel: the others are notified, and the
trade is cancelled only when every team has asked. A team can withdraw its request until then. Until every team has
asked, the trade keeps processing on schedule. Requests are stored on the trade as `cancel_requests[team_id]`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional

from fastapi import HTTPException

from routes.notification_events import EVT_TRADE_PROPOSED
from services import trade_parties

Notify = Callable[..., Awaitable]
Broadcast = Callable[..., Awaitable]


def _label(trade: dict) -> str:
    teams = trade.get("parties") or []
    if teams:
        return " ↔ ".join(p.get("team_name") or "?" for p in teams)
    return f"{trade.get('proposer_team_name')} ↔ {trade.get('target_team_name')}"


async def state(db, trade: dict, user: dict) -> dict:
    """What the trade card needs: whether this user can ask to cancel, and which teams have."""
    mine = await trade_parties.team_of_user(db, trade, user)
    asked = set((trade.get("cancel_requests") or {}).keys())
    teams = await trade_parties.teams(db, trade)
    return {
        "can_request": bool(mine) and trade.get("status") == "pending",
        "you_asked": bool(mine) and str(mine["_id"]) in asked,
        "asked": [t.get("name") for t in teams if str(t["_id"]) in asked],
        "waiting_on": [t.get("name") for t in teams if str(t["_id"]) not in asked],
    }


async def _tell(db, notify: Notify, trade: dict, users, title: str, message: str) -> None:
    for uid in users:
        try:
            await notify(uid, EVT_TRADE_PROPOSED, title, message, trade["league_id"], f"/transactions/trade/{trade['_id']}")
        except Exception:
            pass


async def request(db, trade: dict, user: dict, notify: Notify, broadcast: Broadcast) -> dict:
    """The user's team asks to cancel. Cancels the trade when it was the last team to ask."""
    mine = await _party(db, trade, user)
    key = str(mine["_id"])
    if key in (trade.get("cancel_requests") or {}):
        return {"trade_id": str(trade["_id"]), "status": trade["status"], "message": "You already asked to cancel this trade",
                **await state(db, trade, user)}
    now = datetime.now(timezone.utc).isoformat()
    await db.trades.update_one({"_id": trade["_id"], "status": "pending"},
                               {"$set": {f"cancel_requests.{key}": {"user_id": str(user["_id"]), "at": now}}})
    fresh = await db.trades.find_one({"_id": trade["_id"]})
    asked = set((fresh.get("cancel_requests") or {}).keys())
    everyone = trade_parties.team_ids(fresh)
    others = [u for t in await trade_parties.teams(db, fresh) if str(t["_id"]) != key for u in trade_parties.owner_ids_of(t)]
    name = _label(fresh)
    if all(t in asked for t in everyone):
        done = await db.trades.update_one({"_id": trade["_id"], "status": "pending"},
                                          {"$set": {"status": "cancelled", "cancelled_at": now, "cancelled_by_all": True}})
        if done.modified_count:
            await _tell(db, notify, fresh, await trade_parties.user_ids(db, fresh), "Trade cancelled", f"Every team agreed to cancel {name}.")
            await broadcast(f"league_{fresh['league_id']}", "trade_cancelled", {"trade_id": str(trade["_id"]), "proposer": fresh.get("proposer_team_name"),
                                                                                  "target": fresh.get("target_team_name")})
        return {"trade_id": str(trade["_id"]), "status": "cancelled", "cancelled_at": now, "message": "Trade cancelled"}
    await _tell(db, notify, fresh, others, "Cancel requested",
                f"{mine.get('name')} wants to cancel {name}. It is cancelled only if every team asks to cancel; it keeps processing until then.")
    await broadcast(f"league_{fresh['league_id']}", "trade_votes_updated", {"trade_id": str(trade["_id"]), "status": "pending"})
    return {"trade_id": str(trade["_id"]), "status": "pending", "message": "Cancel requested — waiting for the other team(s)",
            **await state(db, fresh, user)}


async def withdraw(db, trade: dict, user: dict, notify: Notify, broadcast: Broadcast) -> dict:
    """The user's team takes its cancel request back."""
    mine = await _party(db, trade, user)
    await db.trades.update_one({"_id": trade["_id"], "status": "pending"}, {"$unset": {f"cancel_requests.{mine['_id']}": ""}})
    fresh = await db.trades.find_one({"_id": trade["_id"]})
    others = [u for t in await trade_parties.teams(db, fresh) if str(t["_id"]) != str(mine["_id"]) for u in trade_parties.owner_ids_of(t)]
    await _tell(db, notify, fresh, others, "Cancel request withdrawn", f"{mine.get('name')} no longer wants to cancel {_label(fresh)}.")
    await broadcast(f"league_{fresh['league_id']}", "trade_votes_updated", {"trade_id": str(trade["_id"]), "status": "pending"})
    return {"trade_id": str(trade["_id"]), "status": "pending", "message": "Cancel request withdrawn", **await state(db, fresh, user)}


async def _party(db, trade: dict, user: dict) -> dict:
    if trade.get("status") != "pending":
        raise HTTPException(400, f"Cannot cancel trade in '{trade.get('status')}' state.")
    mine: Optional[dict] = await trade_parties.team_of_user(db, trade, user)
    if not mine:
        raise HTTPException(403, "Only the teams in this trade can cancel it.")
    return mine
