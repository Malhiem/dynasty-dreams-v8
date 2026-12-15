"""Live team totals: points from games in progress, counted only for games the team owned the player for, and the leagues' goalie rules."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

import live_scoring_worker as worker

T0 = datetime(2026, 11, 10, tzinfo=timezone.utc)


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"live_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def test_in_game_points_use_the_default_weights():
    assert worker._fantasy_points_from_live({"goals": 1, "assists": 2, "plus_minus": 1, "penalty_minutes": 2, "power_play_goals": 1, "short_handed_goals": 1, "shots": 4}, False) == 3 + 4 + 1 - 1 + 1 + 2 + 2
    assert worker._fantasy_points_from_live({"wins": 1, "losses": 0, "saves": 30, "goals_against": 2, "shutouts": 1}, True) == 5 + 6 - 2 + 3
    assert worker._fantasy_points_from_live({"goals": None}, False) == 0 and worker._fantasy_points_from_live({}, True) == 0
    assert worker._as_utc(datetime(2026, 1, 1)).tzinfo is not None and worker._as_utc("text") == "text" and worker._as_utc(None) is None


async def skater(db, *games, **fields):
    return str((await db.players.insert_one({"name": "S", "position": "C", "live_stats": {str(g): {"goals": pts} for g, pts in games}, **fields})).inserted_id)


async def goalie(db, scores, **fields):
    """A goalie whose games are worth 5 x wins: each score is 0, 1 or 2 wins' worth, via shutouts of known value."""
    live = {str(1000 + i): {"wins": 1, "shutouts": 0, "saves": 0, "goals_against": 0, "losses": 0, "_value": s} for i, s in enumerate(scores)}
    for gid, stats in live.items():
        stats["saves"] = int(stats.pop("_value") * 5)      # 0.2 points per save, so value*1 point... plus 5 for the win
    return str((await db.players.insert_one({"name": "G", "position": "G", "player_type": "goalie", "live_stats": live, **fields})).inserted_id)


async def team_total(db, tid):
    return (await db.teams.find_one({"_id": tid}))["live_points"]


def test_a_team_totals_its_rosters_live_games_and_ignores_games_before_it_owned_the_player():
    async def scenario(db):
        lid = str((await db.leagues.insert_one({"name": "L"})).inserted_id)
        a = await skater(db, (1, 2), (2, 1))                 # game 1 on Nov 10, game 2 on Nov 12: worth 6 + 3
        b = await skater(db, (3, 4))
        c = await skater(db, ("oddball", 1))                  # a game id that is not a number is always counted
        await db.games.insert_many([{"nhl_game_id": 1, "date": "2026-11-10T00:00:00"}, {"nhl_game_id": 2, "date": "2026-11-12T00:00:00"}])   # game 3 has no date
        await db.player_ownership_periods.insert_one({"player_id": a, "league_id": lid, "acquired_at": datetime(2026, 11, 11), "released_at": None})   # naive: read as UTC
        await db.player_ownership_periods.insert_one({"player_id": b, "league_id": lid, "acquired_at": T0 - timedelta(days=1), "released_at": T0})
        team = (await db.teams.insert_one({"league_id": lid, "name": "T", "roster": [a, b, c, "nobody"]})).inserted_id
        loner = (await db.teams.insert_one({"league_id": "no-such-league", "name": "Lone", "roster": [a]})).inserted_id
        rows = await worker._recompute_team_live_totals(db)
        assert await team_total(db, team) == 3 + 12 + 3, "game 2 for a (3), game 3 for b (12, no date so it counts), the odd game for c (3)"
        assert {r["team_name"]: r["live_points"] for r in rows} == {"T": 18.0, "Lone": 9.0}
        assert await team_total(db, loner) == 9.0, "a league with no ownership history counts every game on the roster"
    run(scenario)


def test_leagues_can_change_how_a_goalies_games_add_up():
    async def scenario(db):
        scores_wanted = [10, 4, 2, 1]            # each goalie game is 5 (win) + saves * 0.2 = 5 + score
        async def league_and_team(**rules):
            lid = str((await db.leagues.insert_one({"name": "L", "differentiate_goalie_scoring": True, **rules})).inserted_id)
            g = await goalie(db, scores_wanted)
            return lid, g
        game_values = sorted([5 + s for s in scores_wanted], reverse=True)     # 15, 9, 7, 6

        async def total(name, **rules):
            lid, g = await league_and_team(**rules)
            team = (await db.teams.insert_one({"league_id": lid, "name": name, "roster": [g]})).inserted_id
            return team, lid, g
        t_cum, *_ = await total("cumulative")
        t_cap, *_ = await total("capped", goalie_scoring_method="cumulative", goalie_gp_limit_enabled=True, goalie_gp_limit=2)
        t_best, *_ = await total("best", goalie_scoring_method="best_x", goalie_best_x_count=3)
        t_best_cap, *_ = await total("bestcap", goalie_scoring_method="best_x", goalie_best_x_count=3, goalie_gp_limit_enabled=True, goalie_gp_limit=1)
        t_avg, *_ = await total("average", goalie_scoring_method="average_multiplied", goalie_avg_multiplier_count=2)
        t_lock_none, *_ = await total("lock-none", goalie_scoring_method="daily_lock", goalie_gp_limit_enabled=True, goalie_gp_limit=3)
        # a goalie locked in on specific days: only the games played on those days count
        lid = str((await db.leagues.insert_one({"name": "L", "differentiate_goalie_scoring": True, "goalie_scoring_method": "daily_lock"})).inserted_id)
        g = await goalie(db, scores_wanted)
        t_locked = (await db.teams.insert_one({"league_id": lid, "name": "locked", "roster": [g], "goalie_daily_lock": {"2026-11-10": g},
                                               "live_stats_game_dates": {"1000": "2026-11-10", "1001": "2026-11-10", "1002": "2026-11-11"}})).inserted_id
        t_locked_nomatch = (await db.teams.insert_one({"league_id": lid, "name": "locked-nomatch", "roster": [g], "goalie_daily_lock": {"2026-11-10": g}, "live_stats_game_dates": {}})).inserted_id
        t_locked_cap = (await db.teams.insert_one({"league_id": lid, "name": "locked-cap", "roster": [g], "goalie_daily_lock": {"2026-11-10": g},
                                                   "live_stats_game_dates": {"1000": "2026-11-10", "1001": "2026-11-10", "1002": "2026-11-10"}})).inserted_id
        await db.leagues.update_one({"_id": ObjectId(lid)}, {"$set": {"goalie_gp_limit_enabled": True, "goalie_gp_limit": 2}})
        await worker._recompute_team_live_totals(db)
        assert await team_total(db, t_cum) == sum(game_values) == 37
        assert await team_total(db, t_cap) == 15 + 9
        assert await team_total(db, t_best) == 15 + 9 + 7
        assert await team_total(db, t_best_cap) == 15
        assert await team_total(db, t_avg) == round(37 / 4 * 2, 2)
        assert await team_total(db, t_lock_none) == 15 + 9 + 7, "no lock set: all games, limited to the best three"
        assert await team_total(db, t_locked_nomatch) == 15 + 9, "no date matches the lock, so every game counts (capped at two)"
        assert await team_total(db, t_locked) == 15 + 9, "only the two games played on the locked day count"
        assert await team_total(db, t_locked_cap) == 15 + 9
    run(scenario)
