"""When the last playoff game of a season is final, the season is saved on its own: champion, awards, teams and players."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

import routes.seasons as seasons


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def emit(self, event, payload, room=None):
        self.sent.append((event, payload, room))


def scratch(monkeypatch, scenario, socket=None):
    """Run `scenario(db, socket)` with the seasons router pointed at a throwaway database."""
    async def go():
        loop = asyncio.get_running_loop()
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
        db = client[f"scratch_iter418_{uuid.uuid4().hex[:8]}"]
        sio = socket or FakeSocket()
        monkeypatch.setitem(seasons._deps, "db", db)
        monkeypatch.setitem(seasons._deps, "sio", sio)
        try:
            return await scenario(db, sio)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def league_with_playoffs(db, *, final_status="completed", **league_fields):
    lid = ObjectId()
    await db.leagues.insert_one({"_id": lid, "name": "Auto", "commissioner_id": "c", "current_season_year": 2026, **league_fields})
    league_id = str(lid)
    player = (await db.players.insert_one({"name": "Star", "position": "C", "team": "AAA", "salary": 1_000_000, "season_stats": {"points": 80}})).inserted_id
    champ = await db.teams.insert_one({"league_id": league_id, "name": "Champs", "owner_id": "o1", "roster": [str(player), "not-an-id"], "wins": 10, "championship_won_at": "2026-12-01"})
    other = await db.teams.insert_one({"league_id": league_id, "name": "Runners", "owner_id": None, "roster": [], "wins": 4})
    await db.matchups.insert_many([
        {"league_id": league_id, "is_playoff": True, "week": 20, "status": "completed", "home_team_id": str(champ.inserted_id), "away_team_id": str(other.inserted_id)},
        {"league_id": league_id, "is_playoff": True, "week": 21, "status": final_status, "home_team_id": str(champ.inserted_id), "away_team_id": str(other.inserted_id)},
    ])
    await db.activity_feed.insert_one({"league_id": league_id, "event_type": "championship_awarded", "description": "Champs win", "created_at": datetime.now(timezone.utc)})
    await db.activity_feed.insert_one({"league_id": league_id, "event_type": "something_else", "description": "ignored", "created_at": datetime.now(timezone.utc)})
    return league_id


def test_nothing_is_saved_until_every_final_week_playoff_game_is_done(monkeypatch):
    async def scenario(db, sio):
        assert await seasons._maybe_auto_snapshot_season(str(ObjectId())) is None
        quiet = ObjectId()
        await db.leagues.insert_one({"_id": quiet, "name": "No playoffs"})
        assert await seasons._maybe_auto_snapshot_season(str(quiet)) is None
        done = ObjectId()
        await db.leagues.insert_one({"_id": done, "name": "Done", "current_season_status": "complete"})
        assert await seasons._maybe_auto_snapshot_season(str(done)) is None
        waiting = await league_with_playoffs(db, final_status="in_progress")
        assert await seasons._maybe_auto_snapshot_season(waiting) is None
        assert await db.league_seasons.count_documents({}) == 0 and sio.sent == []
    scratch(monkeypatch, scenario)


def test_the_finished_season_is_saved_with_its_champion_awards_and_players_and_the_league_is_closed(monkeypatch):
    async def scenario(db, sio):
        league_id = await league_with_playoffs(db)
        result = await seasons._maybe_auto_snapshot_season(league_id)
        assert result == {"league_id": league_id, "season_year": 2026, "champion": "Champs", "auto": True}
        saved = await db.league_seasons.find_one({"league_id": league_id})
        assert saved["champion_team_name"] == "Champs" and saved["auto_triggered"] is True and saved["status"] == "complete"
        assert {t["team_name"] for t in saved["teams"]} == {"Champs", "Runners"}
        assert [a["event_type"] for a in saved["awards"]] == ["championship_awarded"]
        assert [p["name"] for p in saved["players"]] == ["Star"], "an unreadable roster entry is skipped"
        league = await db.leagues.find_one({"_id": ObjectId(league_id)})
        assert league["current_season_status"] == "complete" and league["audit_log"][0]["champion"] == "Champs"
        assert sio.sent == [("season_auto_snapshotted", {"league_id": league_id, "season_year": 2026, "champion": "Champs"}, f"league_{league_id}")]
        assert await seasons._maybe_auto_snapshot_season(league_id) is None, "a saved season is not saved twice"
    scratch(monkeypatch, scenario)


def test_a_rotisserie_season_is_saved_without_a_playoff_champion_and_a_broken_socket_changes_nothing(monkeypatch):
    class BrokenSocket:
        async def emit(self, *args, **kwargs):
            raise RuntimeError("socket down")

    async def scenario(db, sio):
        league_id = await league_with_playoffs(db, scoring_format="rotisserie")
        await db.teams.update_many({"league_id": league_id}, {"$unset": {"championship_won_at": ""}})
        result = await seasons._maybe_auto_snapshot_season(league_id)
        assert result["auto"] is True and result["season_year"] == 2026
        saved = await db.league_seasons.find_one({"league_id": league_id})
        assert saved["scoring_format"] == "rotisserie" and len(saved["teams"]) == 2
        assert (await db.leagues.find_one({"_id": ObjectId(league_id)}))["current_season_status"] == "complete"
    scratch(monkeypatch, scenario, socket=BrokenSocket())
