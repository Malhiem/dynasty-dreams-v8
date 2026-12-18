"""Projected vs actual points for a finished week.

A player's projection is fantasy points per game x the games we expect them to
play that week:
  * games = the NHL games their team played in the week (from `games`);
  * goalies do not play both ends of a back-to-back, so a game on the day after
    a counted game is not counted (4 games with one back-to-back -> 3);
  * an injured (IR / OUT) or suspended player is projected for 0 games, and a day-to-day
    player (no IR needed) for half of them;
  * points per game mixes last season's rate with this season's: this season's weight
    grows from 0 to 1 over the first BLEND_FULL_GAMES games, so early weeks lean on last season.

The projection is stored the first time it is computed for a closed week, so
later injuries, trades or stat changes do not rewrite how the week is judged.
This season's points per game comes from the player's season totals under the league's
scoring at that moment, so the week's own games are included in it.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId

from services.condition_metrics import points_from_stats, season_fantasy_points, stat_view
from services.season_totals import season_for
from utils.game_allocation import calc_game_fpts_from_live
from utils.scoring_roster import get_eligible_roster_for_period, week_to_time_range

logger = logging.getLogger("week_projection")

# "Met" means within this many points, or this share of the projection, whichever is larger.
MET_TOLERANCE_POINTS = 1.0
MET_TOLERANCE_SHARE = 0.05
# This season's points-per-game weight is games_played / BLEND_FULL_GAMES, capped at 1.
BLEND_FULL_GAMES = 20
# A day-to-day player is expected to play this share of their team's games.
DAY_TO_DAY_SHARE = 0.5


def is_goalie(player: dict) -> bool:
    return player.get("player_type") == "goalie" or player.get("position") == "G"


def _status(player: dict) -> str:
    return str(player.get("injury_status") or player.get("status") or "").strip().upper()


def unavailable_reason(player: dict) -> Optional[str]:
    """'injured' / 'suspended' when the player is not expected to play at all."""
    status = _status(player)
    if "SUSP" in status:
        return "suspended"
    if status.startswith("IR") or status in ("OUT", "LTIR", "INJURED"):
        return "injured"
    return None


def is_day_to_day(player: dict) -> bool:
    """Hurt but not on IR: may or may not play."""
    status = _status(player)
    return status in ("DTD", "QUESTIONABLE", "DOUBTFUL") or "DAY-TO-DAY" in status or "DAY TO DAY" in status


def expected_games(days: List[date], goalie: bool) -> Tuple[int, int]:
    """(games expected, games dropped for back-to-backs). Skaters play them all."""
    days = sorted(set(days))
    if not goalie:
        return len(days), 0
    counted: List[date] = []
    for d in days:
        if counted and (d - counted[-1]).days == 1:
            continue
        counted.append(d)
    return len(counted), len(days) - len(counted)


def verdict(actual: float, projected: float) -> str:
    tolerance = max(MET_TOLERANCE_POINTS, MET_TOLERANCE_SHARE * abs(projected))
    if actual > projected + tolerance:
        return "exceeded"
    if actual < projected - tolerance:
        return "below"
    return "met"


def _day(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


async def _week_games(db, start: datetime, end: datetime) -> List[dict]:
    first, last = start.date().isoformat(), (end.date() - timedelta(days=1)).isoformat()
    return await db.games.find({"date": {"$gte": first, "$lte": last}}).to_list(5000)


def previous_season_label(start: datetime) -> str:
    """Short label ('2025-26') of the season before the one the week falls in."""
    year = season_for(start.date())["start_year"] - 1
    return f"{year}-{str(year + 1)[2:]}"


def _prior_view(row: dict) -> dict:
    """A `player_season_stats` row under the stat names the scoring uses."""
    return {**row, "shots": row.get("sog", 0), "power_play_goals": row.get("ppg", 0),
            "short_handed_goals": row.get("shg", 0), "blocked_shots": row.get("blocks", 0)}


def blended_points_per_game(current: dict, prior_row: Optional[dict], goalie: bool,
                            scoring_cfg: Optional[dict]) -> Tuple[float, str, float]:
    """(points per game, basis, weight on this season). Early in the season there is
    little to go on, so last season's rate carries the projection and this season's
    takes over as games are played."""
    cur_gp = int(current.get("games_played") or 0)
    cur = season_fantasy_points(current, scoring_cfg) / cur_gp if cur_gp > 0 else None
    prior_gp = int((prior_row or {}).get("games_played") or 0)
    prior = points_from_stats(_prior_view(prior_row), goalie, scoring_cfg) / prior_gp if prior_gp > 0 else None
    if cur is None and prior is None:
        return 0.0, "none", 0.0
    if prior is None:
        return round(cur, 2), "current", 1.0
    if cur is None:
        return round(prior, 2), "previous", 0.0
    weight = min(1.0, cur_gp / BLEND_FULL_GAMES)
    basis = "current" if weight >= 1.0 else "blend"
    return round(weight * cur + (1 - weight) * prior, 2), basis, round(weight, 2)


def project_player(player: dict, games: List[dict], scoring_cfg: Optional[dict],
                   week_game_ids: set, prior_row: Optional[dict] = None) -> Dict[str, Any]:
    goalie = is_goalie(player)
    abbr = player.get("team")
    days = [d for g in games if abbr in (g.get("home_team_abbr"), g.get("away_team_abbr"))
            if (d := _day(g.get("date")))]
    scheduled = len(set(days))
    expected, back_to_back = expected_games(days, goalie)
    reason = unavailable_reason(player)
    day_to_day = not reason and is_day_to_day(player)
    if reason:
        expected = 0
    elif day_to_day:
        expected = round(expected * DAY_TO_DAY_SHARE, 1)

    per_game, basis, weight = blended_points_per_game(stat_view(player), prior_row, goalie, scoring_cfg)

    actual, played = 0.0, 0
    for gid, ls in (player.get("live_stats") or {}).items():
        if str(gid).isdigit() and int(gid) in week_game_ids or gid in week_game_ids:
            actual += calc_game_fpts_from_live(ls, goalie, scoring_cfg)
            played += 1
    projected = round(per_game * expected, 1)
    actual = round(actual, 1)
    note = reason or ("day_to_day" if day_to_day else "back_to_back" if back_to_back else None)
    return {
        "player_id": str(player["_id"]), "name": player.get("name"), "position": player.get("position"),
        "scheduled_games": scheduled, "expected_games": expected, "games_played": played,
        "points_per_game": per_game, "rate_basis": basis, "current_season_weight": weight, "projected": projected, "actual": actual,
        "difference": round(actual - projected, 1), "result": verdict(actual, projected), "note": note,
    }


async def compute_team_projection(db, league: dict, team_id: str, week: int,
                                  scoring_cfg: Optional[dict]) -> Dict[str, Any]:
    start, end = week_to_time_range(league, week)
    if not (start and end):
        return {"team_id": team_id, "players": {}, "projected": 0.0, "actual": 0.0, "result": "met"}
    games = await _week_games(db, start, end)
    game_ids = {g["nhl_game_id"] for g in games if g.get("nhl_game_id") is not None}
    pids = await get_eligible_roster_for_period(db, team_id, str(league["_id"]), start, end)
    players = await db.players.find({"_id": {"$in": [ObjectId(p) for p in pids if ObjectId.is_valid(p)]}}).to_list(200)
    prior = {r["player_id"]: r for r in await db.player_season_stats.find(
        {"season": previous_season_label(start), "season_type": "regular",
         "player_id": {"$in": [str(p["_id"]) for p in players]}}).to_list(500)}
    rows = {str(p["_id"]): project_player(p, games, scoring_cfg, game_ids, prior.get(str(p["_id"]))) for p in players}
    projected = round(sum(r["projected"] for r in rows.values()), 1)
    actual = round(sum(r["actual"] for r in rows.values()), 1)
    return {"team_id": team_id, "players": rows, "projected": projected, "actual": actual,
            "result": verdict(actual, projected)}


async def week_projection(db, league: dict, week: int, *, persist: bool = True) -> Dict[str, Any]:
    """Stored projection for each team in the week, computing (and storing) any missing one.
    Only a closed matchup's projection is stored; an open week is recomputed each time."""
    league_id = str(league["_id"])
    cfg = await db.scoring_configs.find_one({"league_id": league_id})
    matchups = await db.matchups.find({"league_id": league_id, "week": week}).to_list(200)
    teams: Dict[str, Any] = {}
    for m in matchups:
        closed = m.get("status") == "completed"
        for side in ("home", "away"):
            tid = m.get(f"{side}_team_id")
            if not tid or not ObjectId.is_valid(tid):
                continue
            key = {"league_id": league_id, "week": week, "team_id": tid}
            saved = await db.week_projections.find_one(key) if closed else None
            if saved:
                teams[tid] = {**saved["projection"], "computed_at": saved.get("computed_at")}
                continue
            proj = await compute_team_projection(db, league, tid, week, cfg)
            if closed and persist:
                now = datetime.now(timezone.utc)
                await db.week_projections.update_one(
                    key, {"$setOnInsert": {**key, "projection": proj, "computed_at": now}}, upsert=True)
            teams[tid] = proj
    return {"league_id": league_id, "week": week, "teams": teams,
            "tolerance": {"points": MET_TOLERANCE_POINTS, "share": MET_TOLERANCE_SHARE}}
