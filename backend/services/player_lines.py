"""One player's evaluation line - stats, fantasy points, FP/G, cap hit - in a league's scoring.

Shared by the team roster detail (Rosters page) and the trade pre-set card so a player shows the same numbers
everywhere. `stat_filter` picks the stat bucket (season / regular / playoffs / l30 / l7); flat player fields are the
fallback when a bucket is missing.
"""
from __future__ import annotations

from typing import Callable, Optional

SKATER_KEYS = [
    "goals", "assists", "points", "plus_minus", "penalty_minutes",
    "power_play_goals", "power_play_points", "short_handed_goals",
    "short_handed_points", "game_winning_goals", "shots",
]
GOALIE_KEYS = [
    "wins", "losses", "overtime_losses", "saves", "goals_against",
    "shots_against", "shutouts", "save_pct", "goals_against_avg",
]


def _bucket_stat(p: dict, key: str, stat_filter: str) -> float:
    stats = p.get("stats") or {}
    bucket = stats.get(stat_filter) if isinstance(stats, dict) else None
    source = bucket if isinstance(bucket, dict) and key in bucket else p
    try:
        return float(source.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def player_line(p: dict, stat_filter: str, config: Optional[dict], fantasy_fn: Optional[Callable],
                cap_hit: Optional[float] = None, include_cap: bool = False) -> dict:
    pos = (p.get("position") or p.get("primary_position") or "").split(",")[0].strip() or "—"
    cats = {k: _bucket_stat(p, k, stat_filter) for k in (GOALIE_KEYS if pos == "G" else SKATER_KEYS)}
    bucket = (p.get("stats") or {}).get(stat_filter) if isinstance(p.get("stats"), dict) else None
    gp = int((bucket or {}).get("games_played") or p.get("games_played") or p.get("gp") or 0)
    if fantasy_fn:
        try:
            fp = float(fantasy_fn({**p, **cats, "games_played": gp}, config) or 0)
        except Exception:
            fp = _bucket_stat(p, "fantasy_points", stat_filter)
    else:
        fp = _bucket_stat(p, "fantasy_points", stat_filter)
    fp_pg = (fp / gp) if gp > 0 else 0
    out = {
        "id": str(p.get("_id")),
        "name": p.get("name") or p.get("full_name") or "—",
        "position": pos,
        "fantasy_points": round(fp, 1) if fp else 0,
        "fp_per_game": round(fp_pg, 2) if fp_pg else 0,
        "games_played": gp,
        "nhl_team": p.get("team") or p.get("nhl_team") or "",
        "stats": cats,
    }
    if include_cap:
        out["cap_hit"] = cap_hit if cap_hit is not None else (p.get("cap_hit") or p.get("salary") or 0)
    return out
