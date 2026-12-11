"""One player's evaluation line - the league's scored stats, fantasy points, FP/G, cap hit - in a league's scoring.

Shared by the team roster detail (Rosters page) and the trade pre-set card so a player shows the same numbers
everywhere. `stat_filter` picks the stat bucket (season / regular / playoffs / l30 / l7); flat player fields are the
fallback when a bucket is missing. `window_lines` builds last-N-days lines from game logs for the trade card.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from services.stat_categories import CATEGORIES, RATE_KEYS, label_of, read_player_field, scored_keys

SKATER_KEYS = [
    "goals", "assists", "points", "plus_minus", "penalty_minutes",
    "power_play_goals", "power_play_points", "short_handed_goals",
    "short_handed_points", "game_winning_goals", "shots",
]
GOALIE_KEYS = [
    "wins", "losses", "overtime_losses", "saves", "goals_against",
    "shots_against", "shutouts", "save_pct", "goals_against_avg",
]
WINDOWS = {"l30": 30, "l7": 7}


def _bucket_stat(p: dict, key: str, stat_filter: str) -> float:
    stats = p.get("stats") or {}
    bucket = stats.get(stat_filter) if isinstance(stats, dict) else None
    source = bucket if isinstance(bucket, dict) and key in bucket else p
    try:
        return float(source.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _weights(config: Optional[dict], goalie: bool) -> dict:
    from utils.game_allocation import DEFAULT_GOALIE_SCORING, DEFAULT_SKATER_SCORING
    name, default = ("goalie_scoring", DEFAULT_GOALIE_SCORING) if goalie else ("skater_scoring", DEFAULT_SKATER_SCORING)
    return (config or {}).get(name) or default


def scored_line(values: dict, weights: dict) -> list[dict]:
    """The league's scored categories as [{key, label, abbr, value}]; value is None when the data has no such stat."""
    out = []
    for key in scored_keys(weights):
        label, abbr = label_of(key)
        v = read_player_field(values, key)
        out.append({"key": key, "label": label, "abbr": abbr, "value": None if v is None else round(v, 3 if key in RATE_KEYS else 1)})
    return out


def _fantasy(fantasy_fn, values: dict, config, fallback: float) -> float:
    if not fantasy_fn:
        return fallback
    try:
        return float(fantasy_fn(values, config) or 0)
    except Exception:
        return fallback


def player_line(p: dict, stat_filter: str, config: Optional[dict], fantasy_fn: Optional[Callable],
                cap_hit: Optional[float] = None, include_cap: bool = False) -> dict:
    pos = (p.get("position") or p.get("primary_position") or "").split(",")[0].strip() or "—"
    goalie = pos == "G"
    cats = {k: _bucket_stat(p, k, stat_filter) for k in (GOALIE_KEYS if goalie else SKATER_KEYS)}
    bucket = (p.get("stats") or {}).get(stat_filter) if isinstance(p.get("stats"), dict) else None
    gp = int((bucket or {}).get("games_played") or p.get("games_played") or p.get("gp") or 0)
    weights = _weights(config, goalie)
    # values for every scored category, read through the alias table so a config's `blocks` finds `blocked_shots`
    source = {**p, **(bucket if isinstance(bucket, dict) else {})}
    scored = scored_line({**source, "games_played": gp}, weights)
    aliased = {row["key"]: row["value"] for row in scored if row["value"] is not None}
    fp = _fantasy(fantasy_fn, {**p, **cats, **aliased, "games_played": gp}, config, _bucket_stat(p, "fantasy_points", stat_filter))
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
        "scored": scored,
    }
    if include_cap:
        out["cap_hit"] = cap_hit if cap_hit is not None else (p.get("cap_hit") or p.get("salary") or 0)
    return out


def _log_values(log: dict) -> dict:
    """A game-log row under every category id that reads from it."""
    out = {}
    for key, entry in CATEGORIES.items():
        for alias in entry[3]:
            if log.get(alias) is not None:
                out[key] = float(log[alias])
                break
    return out


async def window_lines(db, players: Iterable[dict], config: Optional[dict], fantasy_fn: Optional[Callable]) -> dict:
    """{player_id: {"l30": line | None, "l7": line | None}} from the last N days of game logs.

    A window with no games is None. Rate categories (SV%, GAA) are not summed, so they show as unavailable in a window.
    """
    now = datetime.now(timezone.utc)
    out: dict[str, dict] = {}
    for p in players:
        pid = str(p["_id"])
        goalie = (p.get("position") or "").split(",")[0].strip() == "G" or p.get("player_type") == "goalie"
        weights = _weights(config, goalie)
        out[pid] = {}
        for name, days in WINDOWS.items():
            totals: dict[str, float] = {}
            games = 0
            async for log in db.player_game_logs.find({"player_id": pid, "date_dt": {"$gte": now - timedelta(days=days)}}):
                games += 1
                for k, v in _log_values(log).items():
                    totals[k] = totals.get(k, 0.0) + v
            if goalie and not games:         # goalie games live in live_stats, not the logs
                from services.lineup_efficiency import _utc
                from utils.game_allocation import _parse_game_date
                for ls in (p.get("live_stats") or {}).values():
                    at = _parse_game_date(ls.get("updated_at"))
                    if at and now - timedelta(days=days) <= _utc(at):
                        games += 1
                        for k in ("wins", "losses", "overtime_losses", "saves", "goals_against", "shutouts"):
                            totals[k] = totals.get(k, 0.0) + float(ls.get(k) or 0)
            if not games:
                out[pid][name] = None
                continue
            scored = [r for r in scored_line({**totals, "games_played": games}, weights) if r["key"] not in RATE_KEYS]
            aliased = {r["key"]: r["value"] for r in scored if r["value"] is not None}
            fp = _fantasy(fantasy_fn, {**totals, **aliased, "games_played": games, "position": p.get("position"),
                                       "player_type": "goalie" if goalie else "skater"}, config, 0.0)
            out[pid][name] = {"games_played": games, "fantasy_points": round(fp, 1), "fp_per_game": round(fp / games, 2), "scored": scored}
    return out
