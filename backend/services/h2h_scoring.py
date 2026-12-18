"""Dated, ownership-aware live matchup totals and category outcomes."""
from utils.game_allocation import allocate_team_period_fpts, allocate_team_period_roto_stats
from utils.scoring_roster import week_to_time_range


async def live_scores(db, league, matchups):
    """Derive only the current open week's scores; preserve closed/future rows."""
    lid = str(league["_id"])
    earliest = await db.matchups.find_one({"league_id": lid, "status": {"$in": ["scheduled", "in_progress"]}}, sort=[("week", 1)])
    if not earliest:
        return matchups
    week = earliest["week"]
    start, end = week_to_time_range(league, week)
    if not start or not end:
        return matchups
    config = await db.scoring_configs.find_one({"league_id": lid})
    totals = {}
    from services.standings_rank import uses_category_matchups
    by_stats = uses_category_matchups(league)
    for matchup in matchups:
        if matchup.get("week") != week or matchup.get("status") not in ("scheduled", "in_progress"):
            continue
        for side in ("home", "away"):
            tid = matchup.get(side + "_team_id")
            if not tid or tid.startswith("open_slot_"):
                continue
            if tid not in totals:
                if by_stats:      # category leagues: points are the recorded stat, never a scoring formula
                    totals[tid] = await raw_points(db, tid, lid, start, end)
                else:
                    totals[tid] = (await allocate_team_period_fpts(db, tid, lid, start, end, config))["total_fpts"]
            matchup[side + "_score"] = round(totals[tid], 1)
    return matchups


def stat_points(stats: dict) -> float:
    """Recorded points (goals + assists) from a stat line; no scoring settings involved."""
    if "points" in stats:
        return float(stats["points"] or 0)
    return float(stats.get("goals", 0) or 0) + float(stats.get("assists", 0) or 0)


async def raw_points(db, team_id, league_id, start, end) -> float:
    """A team's recorded points for a period, 1:1 with the player stats."""
    stats = await allocate_team_period_roto_stats(db, team_id, league_id, start, end, ["points"])
    return stat_points(stats)


async def category_result(db, league, home_id, away_id, week, adjustments=None):
    from routes.roto import CATEGORY_BY_KEY, DEFAULT_ROTO_CATEGORIES
    start, end = week_to_time_range(league, week)
    categories = league.get("roto_categories") or DEFAULT_ROTO_CATEGORIES
    scored = list(dict.fromkeys([*categories, "points"]))   # points are always tracked for the standings
    if start and end:
        home = await allocate_team_period_roto_stats(db, home_id, str(league["_id"]), start, end, scored)
        away = await allocate_team_period_roto_stats(db, away_id, str(league["_id"]), start, end, scored)
    else:
        from routes.roto import _team_stat_totals
        totals = await _team_stat_totals(db, str(league["_id"]), week)
        home = totals.get(home_id, {}).get("stats", {})
        away = totals.get(away_id, {}).get("stats", {})
    # Commissioner override: stat adjustments are added to a side's stats; a category
    # winner can also be assigned outright, leaving the stats as they are.
    adj = adjustments or {}
    home, away = dict(home), dict(away)
    for side, stats in (("home", home), ("away", away)):
        for key, delta in ((adj.get("stats") or {}).get(side) or {}).items():
            stats[key] = round(stats.get(key, 0) + float(delta), 2)
    forced = adj.get("winners") or {}
    results, wins = [], {home_id: 0, away_id: 0}
    for key in categories:
        a, b = home.get(key, 0), away.get(key, 0)
        higher = CATEGORY_BY_KEY.get(key, {}).get("higher_is_better", True)
        winner = None if a == b else home_id if (a > b) == higher else away_id
        row = {"category": key, "home": a, "away": b}
        if key in forced:
            winner = {"home": home_id, "away": away_id, "tie": None}[forced[key]]
            row["overridden"] = True
        elif any(key in ((adj.get("stats") or {}).get(sd) or {}) for sd in ("home", "away")):
            row["adjusted"] = True
        if winner:
            wins[winner] += 1
        row["winner"] = winner
        results.append(row)
    winner = None if wins[home_id] == wins[away_id] else max(wins, key=wins.get)
    return {"winner": winner, "home_category_stats": home, "away_category_stats": away,
            "category_results": results, "home_categories_won": wins[home_id],
            "away_categories_won": wins[away_id],
            "categories_tied": sum(1 for row in results if not row["winner"]),
            "home_points": stat_points(home), "away_points": stat_points(away)}
