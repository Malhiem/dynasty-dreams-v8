"""Each team's category record (categories won / lost / tied over the regular season).

The closed regular-season matchup rows are the source of truth. The team counters
`category_wins`, `category_losses` and `category_ties` are rebuilt from them (never incremented),
so a re-score or commissioner adjustment cannot leave them out of step.
"""
from __future__ import annotations

from collections import defaultdict

from bson import ObjectId


def tally(matchups: list) -> dict:
    """{team_id: {"category_wins", "category_losses", "category_ties"}} from closed matchup rows."""
    record: dict = defaultdict(lambda: {"category_wins": 0, "category_losses": 0, "category_ties": 0})
    for m in matchups:
        home, away = m.get("home_team_id"), m.get("away_team_id")
        if not home or not away or m.get("category_results") is None:
            continue
        hw, aw = int(m.get("home_categories_won") or 0), int(m.get("away_categories_won") or 0)
        ties = m.get("categories_tied")
        if ties is None:
            ties = sum(1 for row in m["category_results"] if not row.get("winner"))
        record[home]["category_wins"] += hw
        record[home]["category_losses"] += aw
        record[away]["category_wins"] += aw
        record[away]["category_losses"] += hw
        record[home]["category_ties"] += ties
        record[away]["category_ties"] += ties
    return record


async def rebuild_category_record(db, league_id: str) -> None:
    rows = await db.matchups.find(
        {"league_id": league_id, "status": {"$in": ["completed", "final"]},
         "is_playoff": {"$ne": True}, "is_consolation": {"$ne": True}}).to_list(10000)
    record = tally(rows)
    async for team in db.teams.find({"league_id": league_id}, {"_id": 1}):
        mine = record.get(str(team["_id"]), {"category_wins": 0, "category_losses": 0, "category_ties": 0})
        await db.teams.update_one({"_id": team["_id"]}, {"$set": mine})
