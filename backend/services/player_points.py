"""Per-game fantasy points for a set of players, in a league's scoring, stamped with the puck-drop time.

Shared by the manager-skill measures (waiver, draft and trade value) so they all read games the way scoring does.
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

from bson import ObjectId

from services.lineup_efficiency import _utc


async def load_games(db, league_id: str, player_ids: Iterable[str]) -> dict[str, list[tuple[datetime, float]]]:
    """{player_id: [(game start in UTC, fantasy points)]}; players with no games map to an empty list."""
    from utils.game_allocation import _build_game_date_map, _parse_game_date, calc_game_fpts_from_live

    ids = list(dict.fromkeys(i for i in player_ids if i))
    players = await db.players.find(
        {"_id": {"$in": [ObjectId(i) for i in ids]}}, {"position": 1, "player_type": 1, "live_stats": 1}).to_list(len(ids) + 1)
    game_ids = []
    for p in players:
        for gid in (p.get("live_stats") or {}):
            try:
                game_ids.append(int(gid))
            except (TypeError, ValueError):
                pass
    starts = await _build_game_date_map(db, game_ids)
    config = await db.scoring_configs.find_one({"league_id": league_id})
    out: dict[str, list] = {i: [] for i in ids}
    for p in players:
        goalie = p.get("player_type") == "goalie" or p.get("position") == "G"
        for gid, ls in (p.get("live_stats") or {}).items():
            try:
                at = starts.get(int(gid))
            except (TypeError, ValueError):
                at = None
            at = _utc(at or _parse_game_date(ls.get("updated_at")))
            if at is not None:
                out[str(p["_id"])].append((at, calc_game_fpts_from_live(ls, goalie, config)))
    return out


def points_between(games: list[tuple[datetime, float]], t0: datetime, t1: datetime, active=None) -> float:
    """Points from games in [t0, t1); `active(at)` (optional) keeps only games where it returns True."""
    return sum(f for at, f in games if t0 <= at < t1 and (active is None or active(at)))
