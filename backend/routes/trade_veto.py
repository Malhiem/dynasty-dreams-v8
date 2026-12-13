"""Voting on, vetoing and settling a trade that is in its processing window. Rules live in services/trade_veto.py."""
from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

from routes.league_guards import require_league_member
from services import trade_veto
from trade_waiver_engine import TradeVote

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


async def _load(trade_id: str, request: Request):
    """(trade, league, user): authenticate, load the trade, then verify league membership."""
    db = _deps["db"]
    user = await _deps["get_current_user"](request)
    trade = await db.trades.find_one({"_id": _deps["_safe_object_id"](trade_id, "trade_id")})
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")
    league = await require_league_member(db, user, trade["league_id"])
    return trade, league, user


async def _notify(*args, **kwargs):
    fn = _deps.get("create_notification")
    return await fn(*args, **kwargs) if fn else None


async def _broadcast(*args, **kwargs):
    return await _deps["broadcast_to_room"](*args, **kwargs)


@router.post("/trades/{trade_id}/vote")
async def vote_on_trade(trade_id: str, input: TradeVote, request: Request):
    """Cast or change your team's Veto/Approve vote while the trade is in review. One vote per team; changing it is
    allowed any time unless the league uses slow mode (429 until the next allowed change). Meeting the veto threshold
    cancels the trade or holds it for a commissioner, per the league's veto action."""
    trade, league, user = await _load(trade_id, request)
    return await trade_veto.cast(_deps["db"], trade, league, user, input.vote, _notify, _broadcast)


@router.get("/trades/{trade_id}/votes")
async def get_trade_votes(trade_id: str, request: Request):
    """Tally, threshold, your vote, slow-mode wait, review state, and who voted how (commissioners, or everyone when the
    league's voting is not anonymous)."""
    trade, league, user = await _load(trade_id, request)
    return await trade_veto.view(_deps["db"], trade, league, user)


@router.post("/trades/{trade_id}/veto-decision")
async def decide_trade_veto(trade_id: str, payload: dict, request: Request):
    """Commissioner / admin: body {"decision": "cancel" | "allow"}. `cancel` vetoes a trade in review; `allow` lets a trade
    that reached the veto threshold go on to process."""
    trade, league, user = await _load(trade_id, request)
    return await trade_veto.decide(_deps["db"], trade, league, user, str(payload.get("decision") or ""), _notify, _broadcast)


@router.post("/trades/{trade_id}/commissioner-view")
async def commissioner_view_trade(trade_id: str, request: Request):
    """Commissioner / admin: record in the league activity feed that they opened this trade's details."""
    trade, league, user = await _load(trade_id, request)
    return await trade_veto.record_commissioner_view(_deps["db"], trade, league, user)

