"""Pre-set where incoming players go (Bench, IR, Minors) while a trade is processing. See services/trade_presets.py."""
from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

from services import trade_presets

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


async def _load(trade_id: str, request: Request):
    """(trade, the caller's team that receives players in it). 404 for strangers, 409 unless the trade is processing."""
    db = _deps["db"]
    user = await _deps["get_current_user"](request)
    trade = await db.trades.find_one({"_id": _deps["_safe_object_id"](trade_id, "trade_id")})
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")
    team_ids = {to for _, to, _ in trade_presets.trade_transfers(trade) if to}
    mine = None
    async for team in db.teams.find({"_id": {"$in": [ObjectId(t) for t in team_ids]}}):
        if str(user["_id"]) in trade_presets.owners_of(team):
            mine = team
            break
    if not mine:
        raise HTTPException(status_code=404, detail="Trade not found")        # not a receiving owner: don't confirm it exists
    if trade.get("status") != "pending":
        raise HTTPException(status_code=409, detail="Presets can be set while the trade is processing")
    return trade, mine


@router.get("/trades/{trade_id}/incoming-roster")
async def get_incoming_roster(trade_id: str, request: Request):
    trade, team = await _load(trade_id, request)
    return await trade_presets.preview(_deps["db"], trade, team, _deps.get("calculate_fantasy_points"))


@router.put("/trades/{trade_id}/incoming-roster")
async def set_incoming_roster(trade_id: str, payload: dict, request: Request):
    """Body: {"presets": {"<player_id>": "bench" | "ir" | "minors"}}. Replaces the team's presets for this trade."""
    trade, team = await _load(trade_id, request)
    presets = payload.get("presets")
    if not isinstance(presets, dict):
        raise HTTPException(status_code=400, detail="presets must be an object of player id to bench, ir or minors")
    return await trade_presets.save(_deps["db"], trade, team, presets, _deps.get("calculate_fantasy_points"))
