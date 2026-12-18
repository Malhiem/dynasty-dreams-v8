"""The trade analyzer's projection blends a player's season rate with the last two weeks."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import trade_analyzer


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"analyzer_{uuid.uuid4().hex[:10]}"]
    seen = []

    def calc(payload, cfg):
        seen.append(payload)
        return 2.0 * payload.get("points", 0) + 0.5 * payload.get("saves", 0)

    monkeypatch.setattr(trade_analyzer, "_deps", {**trade_analyzer._deps, "calculate_fantasy_points": calc})
    try:
        yield {"db": db, "run": loop.run_until_complete, "seen": seen}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def logs(db, run, pid, count, days_ago=3, **stats):
    run(db.player_game_logs.insert_many([{"player_id": pid, "date_dt": datetime.now(timezone.utc) - timedelta(days=days_ago), **stats} for _ in range(count)]))


def test_a_player_with_recent_games_is_projected_sixty_percent_season_rate_forty_percent_recent_rate(world):
    db, run = world["db"], world["run"]
    pid = ObjectId()
    player = {"_id": pid, "position": "C", "points": 40, "games_played": 20}
    logs(db, run, str(pid), 4, points=2)
    logs(db, run, str(pid), 3, days_ago=30, points=9)
    out = run(trade_analyzer._player_blended_fpg(db, player, None))
    assert out["season_fpg"] == 4.0 and out["recent_fpg"] == 4.0 and out["gp_recent"] == 4 and out["gp_season"] == 20
    assert out["blended_fpg"] == pytest.approx(4.0) and out["source"] == "blended"
    hot = {"_id": pid, "position": "C", "points": 20, "games_played": 20}
    logs(db, run, str(pid), 4, points=6)
    run(db.player_game_logs.delete_many({"points": 2}))
    out = run(trade_analyzer._player_blended_fpg(db, hot, None))
    assert out["season_fpg"] == 2.0 and out["recent_fpg"] == 12.0 and out["blended_fpg"] == pytest.approx(0.6 * 2.0 + 0.4 * 12.0)


def test_without_recent_games_the_season_rate_stands_and_a_player_with_no_games_projects_zero(world):
    db, run = world["db"], world["run"]
    out = run(trade_analyzer._player_blended_fpg(db, {"_id": "p", "position": "D", "points": 10, "games_played": 5}, None))
    assert out["season_fpg"] == 4.0 and out["recent_fpg"] == 0.0 and out["gp_recent"] == 0 and out["blended_fpg"] == 4.0 and out["source"] == "season_only"
    nothing = run(trade_analyzer._player_blended_fpg(db, {"_id": "q"}, None))
    assert nothing["season_fpg"] == 0.0 and nothing["blended_fpg"] == 0.0 and nothing["gp_season"] == 0


def test_goalies_are_valued_on_their_own_stats_and_recent_goalie_logs_count_saves_and_wins(world):
    db, run, seen = world["db"], world["run"], world["seen"]
    pid = ObjectId()
    logs(db, run, str(pid), 2, saves=30, wins=1, goals_against=2, losses=0, shutouts=0)
    out = run(trade_analyzer._player_blended_fpg(db, {"_id": pid, "position": "G", "saves": 600, "games_played": 20}, None))
    assert out["season_fpg"] == 15.0 and out["recent_fpg"] == 15.0
    assert all(p["player_type"] == "goalie" for p in seen) and seen[-1]["wins"] == 2 and seen[-1]["saves"] == 60
    run(trade_analyzer._player_blended_fpg(db, {"_id": "x", "player_type": "goalie"}, None))
    assert seen[-1]["player_type"] == "goalie" and seen[-1]["position"] == "C"
