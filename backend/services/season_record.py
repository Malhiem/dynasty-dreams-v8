"""Team records, kept apart for the regular season, the playoffs and the consolation bracket.

A team's `wins`, `losses`, `ties`, `points_for` and `points_against` are its regular-season
record only. Playoff games are counted in `playoff_*` fields and consolation games in
`consolation_*` fields, so the regular-season standings, seeding and tiebreakers never move
once the playoffs start.
"""
from __future__ import annotations

from typing import Dict

from bson import ObjectId

RECORD_KEYS = ("wins", "losses", "ties", "points_for", "points_against")
FINAL_STATUSES = ["completed", "final"]


def stage_prefix(matchup: dict) -> str:
    """"" for a regular-season game, "playoff_" or "consolation_" for the others."""
    if matchup.get("is_playoff"):
        return "playoff_"
    if matchup.get("is_consolation"):
        return "consolation_"
    return ""


def outcome_inc(prefix: str, mine: float, theirs: float, result: str) -> Dict[str, float]:
    """$inc document for one team. result is "win", "loss" or "tie"."""
    field = {"win": "wins", "loss": "losses", "tie": "ties"}[result]
    return {prefix + field: 1, prefix + "points_for": mine, prefix + "points_against": theirs}


async def count_result(db, matchup: dict, home_score: float, away_score: float, winner) -> None:
    """Add one closed game to both teams' records for the stage it belongs to."""
    prefix = stage_prefix(matchup)
    home, away = matchup["home_team_id"], matchup["away_team_id"]
    if winner == home:
        results = ("win", "loss")
    elif winner == away:
        results = ("loss", "win")
    else:
        results = ("tie", "tie")
    await db.teams.update_one({"_id": ObjectId(home)}, {"$inc": outcome_inc(prefix, home_score, away_score, results[0])})
    await db.teams.update_one({"_id": ObjectId(away)}, {"$inc": outcome_inc(prefix, away_score, home_score, results[1])})
    if prefix:
        await db.matchups.update_one({"_id": matchup["_id"]}, {"$set": {"record_separated": True}})


def tally_stage(matchups: list, prefix: str) -> dict:
    """{team_id: {<prefix>wins, ...}} from closed matchup rows of one stage."""
    out: dict = {}
    for m in matchups:
        home, away = m.get("home_team_id"), m.get("away_team_id")
        if not home or not away:
            continue
        hs, a_s = float(m.get("home_score") or 0), float(m.get("away_score") or 0)
        winner = m.get("winner")
        for tid, mine, theirs in ((home, hs, a_s), (away, a_s, hs)):
            row = out.setdefault(tid, {prefix + k: 0 for k in RECORD_KEYS})
            result = "tie" if not winner else ("win" if winner == tid else "loss")
            for k, v in outcome_inc(prefix, mine, theirs, result).items():
                row[k] = round(row[k] + v, 2)
    return out


async def rebuild_playoff_records(db, league_id: str) -> None:
    """Set every team's playoff and consolation record from the closed matchup rows."""
    rows = await db.matchups.find({"league_id": league_id, "status": {"$in": FINAL_STATUSES}}).to_list(10000)
    for prefix, pick in (("playoff_", lambda m: m.get("is_playoff")),
                         ("consolation_", lambda m: m.get("is_consolation") and not m.get("is_playoff"))):
        record = tally_stage([m for m in rows if pick(m)], prefix)
        async for team in db.teams.find({"league_id": league_id}, {"_id": 1}):
            await db.teams.update_one({"_id": team["_id"]},
                                      {"$set": record.get(str(team["_id"]), {prefix + k: 0 for k in RECORD_KEYS})})


async def separate_playoff_results(db, league_id: str) -> int:
    """One-time fix for leagues that counted playoff games in the season record: take each
    unseparated playoff or consolation game out of the regular-season counters, then rebuild
    the playoff and consolation records. Safe to run again; returns the games moved."""
    rows = await db.matchups.find({
        "league_id": league_id, "status": {"$in": FINAL_STATUSES}, "record_separated": {"$ne": True},
        "$or": [{"is_playoff": True}, {"is_consolation": True}]}).to_list(10000)
    for m in rows:
        if not m.get("home_team_id") or not m.get("away_team_id"):
            continue
        hs, a_s, winner = float(m.get("home_score") or 0), float(m.get("away_score") or 0), m.get("winner")
        for tid, mine, theirs in ((m["home_team_id"], hs, a_s), (m["away_team_id"], a_s, hs)):
            result = "tie" if not winner else ("win" if winner == tid else "loss")
            undo = {k: -v for k, v in outcome_inc("", mine, theirs, result).items()}
            await db.teams.update_one({"_id": ObjectId(tid)}, {"$inc": undo})
        await db.matchups.update_one({"_id": m["_id"]}, {"$set": {"record_separated": True}})
    await rebuild_playoff_records(db, league_id)
    return len(rows)
