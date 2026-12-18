"""Playoff ties in category leagues are settled by the league's own tiebreakers."""
from __future__ import annotations

from collections import defaultdict

from services.category_record import tally
from services.standings_rank import break_tie, load_head_to_head


def regular_season_view(teams: list, matchups: list) -> list:
    """Teams with their record and points as they stood after the regular season. The team counters also take in
    playoff games, so a tie is judged on the regular-season matchup rows instead."""
    rows = [m for m in matchups if m.get("status") in ("completed", "final") and not m.get("is_playoff") and not m.get("is_consolation")]
    stats: dict = defaultdict(lambda: {"wins": 0, "losses": 0, "ties": 0, "points_for": 0.0, "points_against": 0.0, "live_points": 0})
    for m in rows:
        home, away = m.get("home_team_id"), m.get("away_team_id")
        if not home or not away:
            continue
        hs, as_ = float(m.get("home_score") or 0), float(m.get("away_score") or 0)
        stats[home]["points_for"] += hs
        stats[home]["points_against"] += as_
        stats[away]["points_for"] += as_
        stats[away]["points_against"] += hs
        if m.get("winner") == home:
            stats[home]["wins"] += 1
            stats[away]["losses"] += 1
        elif m.get("winner") == away:
            stats[away]["wins"] += 1
            stats[home]["losses"] += 1
        else:
            stats[home]["ties"] += 1
            stats[away]["ties"] += 1
    categories = tally(rows)
    empty = {"category_wins": 0, "category_losses": 0, "category_ties": 0}
    return [{**t, **stats[str(t["_id"])], **categories.get(str(t["_id"]), empty)} for t in teams]


async def playoff_tie_winner(db, league: dict, home_id: str, away_id: str):
    """Team id that wins a tied playoff matchup: the one the regular-season standings rank higher, which is standings
    points and then the league's tiebreakers in its manager's order. None if they cannot separate the two teams."""
    league_id = str(league["_id"])
    teams = await db.teams.find({"league_id": league_id}).to_list(500)
    by_id = {str(t["_id"]): t for t in teams}
    if home_id not in by_id or away_id not in by_id:
        return None
    matchups = await db.matchups.find({"league_id": league_id}).to_list(20000)
    view = {str(t["_id"]): t for t in regular_season_view(teams, matchups)}
    h2h = await load_head_to_head(db, league_id)
    return break_tie(view[home_id], view[away_id], h2h, league, list(view.values()))
