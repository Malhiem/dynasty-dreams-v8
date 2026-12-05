"""League trophies: which exist, which a league has switched off, and the playoff MVP.

A league manager can switch any trophy off (`trophies_enabled`: {key: False}); a missing key
means on. Switching one off hides it in the Trophy Room and League History; nothing is deleted,
so it comes back when it is switched on again. Team awards that conditional trades read
(division winner, champion, ...) are not affected.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from bson import ObjectId

TROPHIES: Dict[str, str] = {
    "champion": "Champion",
    "runner_up": "Runner-up",
    "consolation_winner": "Consolation bracket winner",
    "presidents_trophy": "President's Trophy (best regular season)",
    "division_winners": "Division winners",
    "conference_winners": "Conference winners",
    "season_mvp": "Season MVP",
    "playoff_mvp": "Playoff MVP",
    "best_goalie": "Best Goalie",
    "best_defenseman": "Best Defenseman",
}


def valid_toggles(value) -> bool:
    return isinstance(value, dict) and all(k in TROPHIES and isinstance(v, bool) for k, v in value.items())


def is_enabled(league: Optional[dict], key: str) -> bool:
    toggles = (league or {}).get("trophies_enabled")
    return not (valid_toggles(toggles) and toggles.get(key) is False)


async def playoff_mvp(db, league: dict) -> Optional[Dict[str, Any]]:
    """The player who scored the most fantasy points for his team across the playoff weeks
    (games the team owned him and had him active, as in matchup scoring)."""
    from utils.game_allocation import allocate_team_period_fpts
    from utils.scoring_roster import week_to_time_range

    league_id = str(league["_id"])
    rows = await db.matchups.find({"league_id": league_id, "is_playoff": True,
                                   "is_consolation": {"$ne": True}}).to_list(500)
    weeks = sorted({int(m["week"]) for m in rows if m.get("week")})
    team_ids = {t for m in rows for t in (m.get("home_team_id"), m.get("away_team_id")) if t and ObjectId.is_valid(t)}
    if not weeks or not team_ids:
        return None
    start, _ = week_to_time_range(league, weeks[0])
    _, end = week_to_time_range(league, weeks[-1])
    if not (start and end):
        return None
    config = await db.scoring_configs.find_one({"league_id": league_id})
    best = None
    for tid in team_ids:
        alloc = await allocate_team_period_fpts(db, tid, league_id, start, end, config)
        for pid, row in (alloc.get("player_breakdown") or {}).items():
            if best is None or row["fpts"] > best["fpts"]:
                best = {"player_id": pid, "fpts": row["fpts"], "games": row["games"], "team_id": tid}
    if not best or best["fpts"] <= 0:
        return None
    player = await db.players.find_one({"_id": ObjectId(best["player_id"])}, {"name": 1, "position": 1, "team": 1})
    owner = await db.teams.find_one({"_id": ObjectId(best["team_id"])}, {"name": 1})
    return {"player_id": best["player_id"], "name": (player or {}).get("name"),
            "position": (player or {}).get("position"), "team": (player or {}).get("team"),
            "points": round(best["fpts"], 2), "games": best["games"],
            "owner_team_id": best["team_id"], "owner_team_name": (owner or {}).get("name")}
