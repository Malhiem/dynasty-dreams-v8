"""League veto of a trade that is in its processing (review) window.

Settings come from League Administration -> Transactions -> Trades (`transactions_config.trades`):
  veto_threshold_teams   how many teams must vote Veto (falls back to the legacy `trade_veto_threshold_pct`)
  voting_system          managers | commissioners | both (unset = any league member, the legacy behavior)
  anonymous_voting       hide who voted how from everyone but commissioners
  veto_action            auto_cancel: the trade is cancelled the moment the threshold is met
                         commissioner_decides: the trade is held (it will not process) until a league admin cancels
                         it or lets it through
  veto_slow_mode_hours   a team may change an existing vote at most once per this many hours (0 = off)

One vote per team: co-owners share a ballot, so the ballot is keyed by team id (a commissioner with no team votes under
`user:<id>`). A vote can be changed until the trade is no longer pending. A vetoed trade is stamped with the season and
posted to the league activity feed, which is what the season trade history reads.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from bson import ObjectId
from fastapi import HTTPException

from routes.league_guards import is_league_manager
from routes.notification_events import EVT_TRADE_DECLINED_OR_VETOED_MINE, EVT_TRADE_VETOED_ANY
from services import trade_cancel, trade_parties

SLOW_MODE_HOURS = (0, 1, 2, 4, 6, 12)
OPEN = ("pending", "accepted")           # statuses in which a trade can still be voted on / vetoed
Notify = Callable[..., Awaitable]
Broadcast = Callable[..., Awaitable]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cfg(league: dict) -> dict:
    return (league.get("transactions_config") or {}).get("trades") or {}


def settings(league: dict) -> dict:
    cfg = _cfg(league)
    slow = int(cfg.get("veto_slow_mode_hours") or 0)
    return {
        "voting_system": cfg.get("voting_system"),
        "anonymous": bool(cfg.get("anonymous_voting", True)),
        "action": cfg.get("veto_action") if cfg.get("veto_action") in ("auto_cancel", "commissioner_decides") else "auto_cancel",
        "slow_mode_hours": slow if slow in SLOW_MODE_HOURS else 0,
    }


def threshold(league: dict) -> dict:
    """{enabled, pct, total_teams, teams_required}. A team count set in Transactions -> Trades wins over the legacy
    percentage; percentages round up so 50% of 12 teams is 6."""
    total = int(league.get("current_teams") or 0)
    teams = _cfg(league).get("veto_threshold_teams")
    if teams is not None:
        required = max(0, int(teams))
        pct = round(required * 100 / total) if total else 0
    else:
        pct = league.get("trade_veto_threshold_pct")
        pct = 50 if pct is None else int(pct)
        required = max(1, math.ceil(total * pct / 100)) if pct > 0 and total > 0 else 0
    enabled = required > 0 and total > 0
    return {"enabled": enabled, "pct": pct, "total_teams": total, "teams_required": required if enabled else 0}


def blurb(league: dict) -> str:
    th = threshold(league)
    if not th["enabled"]:
        return "Vetoes are disabled in this league."
    return f"{th['teams_required']} of {th['total_teams']} teams must vote Veto to block it."


def valid_choices(trade: dict) -> dict:
    """The ballots that count: those of teams outside the trade."""
    in_trade = set(trade_parties.team_ids(trade))
    return {k: v for k, v in ((trade.get("votes") or {}).get("choices") or {}).items() if k not in in_trade}


def recount(choices: dict) -> dict:
    return {"approve": sum(1 for v in choices.values() if v == "approve"),
            "veto": sum(1 for v in choices.values() if v == "veto")}


def _is_commissioner(user: dict, league: dict) -> bool:
    uid = str(user["_id"])
    staff = [league.get("commissioner_id"), *(league.get("co_commissioners") or []), *(league.get("admin_ids") or [])]
    return any(c is not None and str(c) == uid for c in staff)


async def _voting_team(db, user: dict, league_id: str, trade: Optional[dict]) -> tuple[Optional[dict], bool]:
    """(the user's team that may vote, whether the user is only in this trade). Teams in the trade never vote on it."""
    uid = str(user["_id"])
    owned = await db.teams.find({"league_id": league_id, "$or": [{"owner_id": uid}, {"co_owner_ids": uid}]}).to_list(20)
    in_trade = set(trade_parties.team_ids(trade)) if trade else set()
    free = [t for t in owned if str(t["_id"]) not in in_trade]
    return (free[0] if free else None), bool(owned) and not free


async def voter(db, user: dict, league: dict, trade: Optional[dict] = None) -> tuple[Optional[str], Optional[str]]:
    """(ballot key, None) when the user may vote under the league's voting system, else (None, why not)."""
    team, only_in_trade = await _voting_team(db, user, str(league["_id"]), trade)
    if only_in_trade:
        return None, "Teams in this trade can't vote on it"
    system = settings(league)["voting_system"]
    if system is None:
        allowed, why = True, ""
    elif system == "managers":
        allowed, why = bool(team), "Only team managers can vote on trades in this league"
    elif system == "commissioners":
        allowed, why = _is_commissioner(user, league), "Only commissioners can vote on trades in this league"
    else:
        allowed, why = bool(team) or _is_commissioner(user, league), "Only managers and commissioners can vote on trades"
    if not allowed:
        return None, why
    return (str(team["_id"]) if team else f"user:{user['_id']}"), None


def _next_change(ballot: Optional[dict], slow_hours: int) -> Optional[datetime]:
    """When this ballot may be changed again, or None when it can be changed now (or has never been cast)."""
    if not ballot or not slow_hours:
        return None
    stamp = ballot.get("changed_at") or ballot.get("at")
    try:
        last = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    due = last + timedelta(hours=slow_hours)
    return due if due > _now() else None


async def _league_user_ids(db, league_id: str, exclude: set) -> set:
    ids: set = set()
    async for t in db.teams.find({"league_id": league_id}, {"owner_id": 1, "co_owner_ids": 1}):
        ids.update(u for u in [t.get("owner_id"), *(t.get("co_owner_ids") or [])] if u)
    return ids - exclude


def _commissioner_ids(league: dict) -> set:
    return {str(c) for c in [league.get("commissioner_id"), *(league.get("co_commissioners") or []), *(league.get("admin_ids") or [])] if c}


def _parties(trade: dict) -> list:
    ids = [trade.get("proposer_id"), trade.get("target_owner_id"), *[p.get("owner_id") for p in trade.get("parties") or []]]
    return [i for i in dict.fromkeys(ids) if i]


async def _team_names(db, keys) -> dict:
    ids = [ObjectId(k) for k in keys if ObjectId.is_valid(str(k))]
    return {str(t["_id"]): t.get("name") async for t in db.teams.find({"_id": {"$in": ids}}, {"name": 1})}


async def view(db, trade: dict, league: dict, user: dict) -> dict:
    """Everything the trade card needs: tally, threshold, the caller's ballot, slow-mode wait, review state, and (to
    commissioners, or to everyone when voting is not anonymous) who voted how."""
    cfg, th = settings(league), threshold(league)
    key, why = await voter(db, user, league, trade)
    in_trade = set(trade_parties.team_ids(trade))
    ballots = {k: b for k, b in ((trade.get("votes") or {}).get("ballots") or {}).items() if k not in in_trade}
    choices = valid_choices(trade)
    mine = ballots.get(key) if key else None
    party = await trade_parties.team_of_user(db, trade, user)
    wait = _next_change(mine, cfg["slow_mode_hours"])
    commissioner = _is_commissioner(user, league) or is_league_manager(user, league)
    out = {
        "trade_id": str(trade["_id"]), "status": trade.get("status"), "votes": recount(choices), "veto_threshold": th,
        "your_vote": choices.get(key) if key else None, "settings": cfg,
        "can_vote": bool(key) and trade.get("status") in OPEN, "cannot_vote_reason": why,
        "can_change_at": wait.isoformat() if wait else None,
        "veto_review": trade.get("veto_review") or None,
        "is_commissioner": commissioner,
        "can_decide": commissioner and trade.get("status") in OPEN,
        "veto_resolution": trade.get("veto_resolution"),
        "is_party": bool(party),
        "eligible_teams": None if cfg["voting_system"] == "commissioners" else max(0, th["total_teams"] - len(in_trade)),
        "cancel": await trade_cancel.state(db, trade, user),
    }
    if commissioner or not cfg["anonymous"]:
        names = await _team_names(db, ballots.keys())
        out["ballots"] = [{"team_id": k, "team_name": names.get(k) or "Commissioner", "vote": b.get("vote")} for k, b in ballots.items()]
    return out


async def cast(db, trade: dict, league: dict, user: dict, vote: str, notify: Notify, broadcast: Broadcast) -> dict:
    """Record or change the user's team's vote, then apply the veto threshold. Returns the vote response."""
    if trade.get("status") not in OPEN:
        raise HTTPException(400, "Trade is not open for voting")
    if vote not in ("approve", "veto"):
        raise HTTPException(400, "vote must be 'approve' or 'veto'")
    key, why = await voter(db, user, league, trade)
    if not key:
        raise HTTPException(403, why)
    cfg = settings(league)
    votes = trade.get("votes") or {}
    choices, ballots = valid_choices(trade), dict(votes.get("ballots") or {})
    previous = ballots.get(key) or ({"vote": choices[key]} if key in choices else None)
    legacy = choices.get(str(user["_id"]))                     # ballots cast before votes were keyed by team
    if previous is None and legacy:
        previous = {"vote": legacy}
    if previous and previous.get("vote") == vote:
        counts = recount(choices)
        return {"message": "Vote unchanged", "votes": counts, "veto_threshold": threshold(league), "your_vote": vote, "status": trade["status"]}
    if previous:
        wait = _next_change(previous, cfg["slow_mode_hours"])
        if wait:
            raise HTTPException(429, f"Slow mode: your team can change its vote again at {wait.isoformat()}",
                                headers={"Retry-After": str(max(1, int((wait - _now()).total_seconds())))})
    now = _now().isoformat()
    ballot = {"user_id": str(user["_id"]), "vote": vote, "at": (previous or {}).get("at") or now, "changed_at": now}
    update: dict = {"$set": {f"votes.choices.{key}": vote, f"votes.ballots.{key}": ballot}}
    if legacy:
        update["$unset"] = {f"votes.choices.{user['_id']}": ""}
    await db.trades.update_one({"_id": trade["_id"], "status": {"$in": list(OPEN)}}, update)
    fresh = await db.trades.find_one({"_id": trade["_id"]})
    counts = recount(valid_choices(fresh))
    await db.trades.update_one({"_id": trade["_id"]}, {"$set": {"votes.approve": counts["approve"], "votes.veto": counts["veto"],
                               "votes.voters": list(valid_choices(fresh).keys())}})
    outcome = await _apply_threshold(db, fresh, league, counts, notify, broadcast)
    await broadcast(f"league_{trade['league_id']}", "trade_votes_updated",
                    {"trade_id": str(trade["_id"]), "votes": counts, "status": outcome.get("status") or "pending"})
    return {"message": f"Vote {'changed' if previous else 'recorded'}: {vote}", "votes": counts, "veto_threshold": threshold(league),
            "your_vote": vote, **outcome}


async def _apply_threshold(db, trade: dict, league: dict, counts: dict, notify: Notify, broadcast: Broadcast) -> dict:
    th, cfg = threshold(league), settings(league)
    met = th["enabled"] and counts["veto"] >= th["teams_required"]
    review = trade.get("veto_review") or {}
    if met and review.get("status") != "overruled":
        if cfg["action"] == "auto_cancel":
            if await veto(db, trade, league, how="league_vote", counts=counts, notify=notify, broadcast=broadcast):
                return {"status": "vetoed", "message": "Trade vetoed by league vote"}
            return {}
        if review.get("status") != "awaiting_commissioner":
            await db.trades.update_one({"_id": trade["_id"], "status": {"$in": list(OPEN)}}, {"$set": {"veto_review": {
                "status": "awaiting_commissioner", "threshold_met_at": _now().isoformat(), "veto_count": counts["veto"]}}})
            name = f"{trade.get('proposer_team_name')} ↔ {trade.get('target_team_name')}"
            await _fan_out(db, notify, trade, league, "Veto threshold met — commissioner decision needed",
                           f"{name} reached the veto threshold. It is on hold until a commissioner cancels it or lets it through.",
                           to=_commissioner_ids(league) | set(_parties(trade)))
            await broadcast(f"league_{trade['league_id']}", "trade_veto_review", {"trade_id": str(trade["_id"])})
        return {"status": "pending", "veto_review": "awaiting_commissioner"}
    if not met and review.get("status") == "awaiting_commissioner":
        await db.trades.update_one({"_id": trade["_id"]}, {"$unset": {"veto_review": ""}})   # votes changed back below the threshold
    return {}


async def _fan_out(db, notify: Notify, trade: dict, league: dict, title: str, message: str, *, to: set) -> None:
    for uid in to:
        try:
            await notify(uid, EVT_TRADE_DECLINED_OR_VETOED_MINE, title, message, trade["league_id"], "/transactions")
        except Exception:
            pass


async def veto(db, trade: dict, league: dict, *, how: str, counts: Optional[dict], notify: Notify, broadcast: Broadcast,
               by: Optional[str] = None) -> bool:
    """Cancel a pending trade as vetoed (how = league_vote | commissioner), stamp the season and post it to the
    league activity feed (the season trade history). False when it was no longer pending (nothing is changed)."""
    now = _now()
    counts = counts or recount(valid_choices(trade))
    season = int(league.get("current_season_year") or now.year)
    done = await db.trades.update_one({"_id": trade["_id"], "status": {"$in": list(OPEN)}}, {"$set": {
        "status": "vetoed", "vetoed_at": now.isoformat(), "processed_at": now.isoformat(), "vetoed_by": by,
        "veto_resolution": how, "season_year": season, "veto_votes": counts}})
    if not done.modified_count:
        return False
    name = f"{trade.get('proposer_team_name')} ↔ {trade.get('target_team_name')}"
    by_text = "league vote" if how == "league_vote" else "the commissioner"
    try:
        await db.activity_feed.insert_one({
            "league_id": trade["league_id"], "event_type": "trade_vetoed", "trade_id": str(trade["_id"]), "season_year": season,
            "description": f"Trade vetoed by {by_text}: {name}", "message": f"Trade vetoed by {by_text}: {name}",
            "veto_count": counts["veto"], "created_at": now})
    except Exception:
        pass
    parties = set(_parties(trade))
    await _fan_out(db, notify, trade, league, f"Trade vetoed by {by_text}", f"Your trade {name} was vetoed by {by_text}.", to=parties)
    for uid in await _league_user_ids(db, trade["league_id"], parties):
        try:
            await notify(uid, EVT_TRADE_VETOED_ANY, "Trade vetoed in league", f"{name} — vetoed by {by_text}", trade["league_id"], "/transactions")
        except Exception:
            pass
    await broadcast(f"league_{trade['league_id']}", "trade_vetoed", {"trade_id": str(trade["_id"]), "veto_count": counts["veto"], "resolution": how})
    return True


async def decide(db, trade: dict, league: dict, user: dict, decision: str, notify: Notify, broadcast: Broadcast) -> dict:
    """A league admin settles a trade in review: `cancel` vetoes it (any time while pending); `allow` lets a trade that hit
    the threshold go on to process (the vote cannot hold it again)."""
    if not (_is_commissioner(user, league) or is_league_manager(user, league)):
        raise HTTPException(403, "Commissioner or admin required")
    if decision not in ("cancel", "allow"):
        raise HTTPException(400, "decision must be 'cancel' or 'allow'")
    if trade.get("status") not in OPEN:
        raise HTTPException(400, f"Trade is not in review (status={trade.get('status')})")
    if decision == "cancel":
        await veto(db, trade, league, how="commissioner", counts=None, notify=notify, broadcast=broadcast, by=str(user["_id"]))
        return {"trade_id": str(trade["_id"]), "status": "vetoed"}
    if (trade.get("veto_review") or {}).get("status") != "awaiting_commissioner":
        raise HTTPException(400, "This trade has not reached the veto threshold")
    await db.trades.update_one({"_id": trade["_id"]}, {"$set": {"veto_review.status": "overruled", "veto_review.decided_by": str(user["_id"]),
                                                                 "veto_review.decided_at": _now().isoformat()}})
    name = f"{trade.get('proposer_team_name')} ↔ {trade.get('target_team_name')}"
    await _fan_out(db, notify, trade, league, "Commissioner let the trade through", f"{name} reached the veto threshold; the commissioner allowed it to process.",
                   to=set(_parties(trade)))
    await broadcast(f"league_{trade['league_id']}", "trade_votes_updated", {"trade_id": str(trade["_id"]), "status": "pending"})
    return {"trade_id": str(trade["_id"]), "status": "pending", "veto_review": "overruled"}


async def record_commissioner_view(db, trade: dict, league: dict, user: dict) -> dict:
    """A league admin opens the details of a trade they are not in: write it to the league activity feed (audit trail)."""
    if not (_is_commissioner(user, league) or is_league_manager(user, league)):
        raise HTTPException(403, "Commissioner or admin required")
    now = _now()
    who = user.get("name") or user.get("username") or "Commissioner"
    name = f"{trade.get('proposer_team_name')} ↔ {trade.get('target_team_name')}"
    await db.activity_feed.insert_one({
        "league_id": trade["league_id"], "event_type": "commissioner_viewed_trade", "trade_id": str(trade["_id"]),
        "user_id": str(user["_id"]), "description": f"{who} (commissioner) viewed trade details: {name}",
        "message": f"{who} (commissioner) viewed trade details: {name}", "created_at": now})
    return {"trade_id": str(trade["_id"]), "logged": True}

