"""Draft pick rows are seeded for every team in saved or alphabetical order, and added later for teams that join after a draft was made."""
import asyncio
import os
import uuid

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import draft_helpers


def scratch(monkeypatch, scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=asyncio.get_running_loop())
        db = client[f"scratch_iter421_{uuid.uuid4().hex[:8]}"]
        monkeypatch.setitem(draft_helpers._deps, "db", db)
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def league_with_teams(db, names, **league_fields):
    league = (await db.leagues.insert_one({"name": "L", **league_fields})).inserted_id
    ids = {}
    for name in names:
        ids[name] = str((await db.teams.insert_one({"league_id": str(league), "name": name})).inserted_id)
    return str(league), ids


def test_picks_are_seeded_round_by_round_in_alphabetical_order_unless_the_league_saved_an_order(monkeypatch):
    async def scenario(db):
        league, ids = await league_with_teams(db, ["Charlie", "alpha", "Bravo"])
        assert await draft_helpers.seed_draft_picks_for_draft("d1", league, rounds=2, year=2027) == 6
        rows = await db.draft_picks.find({"league_id": league, "draft_id": "d1"}).sort("overall", 1).to_list(10)
        assert [r["original_team_name"] for r in rows] == ["alpha", "Bravo", "Charlie"] * 2
        assert [(r["round"], r["slot"], r["overall"]) for r in rows][:4] == [(1, 1, 1), (1, 2, 2), (1, 3, 3), (2, 1, 4)]
        assert all(r["current_team_id"] == r["original_team_id"] and r["tradeable"] and r["trade_history"] == [] for r in rows)
        assert await draft_helpers.seed_draft_picks_for_draft("d1", league, rounds=2, year=2027) == 0, "seeding twice adds nothing"
        assert await draft_helpers.seed_draft_picks_for_draft("d2", league, rounds=1, year=2027) == 3, "a second draft in the same year gets its own picks"
        await db.draft_order_config.insert_one({"league_id": league, "pick_order": [ids["Charlie"], ids["Bravo"]]})
        assert await draft_helpers.seed_draft_picks_for_draft("d3", league, rounds=1, year=2028) == 3
        rows = await db.draft_picks.find({"draft_id": "d3"}).sort("overall", 1).to_list(10)
        assert [r["original_team_name"] for r in rows] == ["Charlie", "Bravo", "alpha"], "teams the saved order leaves out go last"
        assert await draft_helpers.seed_draft_picks_for_draft("d4", str(ObjectId()), rounds=3, year=2027) == 0
    scratch(monkeypatch, scenario)


def test_teams_added_after_a_draft_was_made_get_their_picks_in_open_drafts_only(monkeypatch):
    async def scenario(db):
        league, ids = await league_with_teams(db, ["Alpha"], season="2027-28")
        assert await draft_helpers.backfill_missing_pick_rows_for_league(league) == 0, "no drafts, no picks"
        dated = (await db.drafts.insert_one({"league_id": league, "status": "scheduled", "year": 2026, "total_rounds": 2})).inserted_id
        seasonal = (await db.drafts.insert_one({"league_id": league, "status": "active", "season": "2025-26", "total_rounds": 1})).inserted_id
        undated = (await db.drafts.insert_one({"league_id": league, "status": "scheduled"})).inserted_id
        done = (await db.drafts.insert_one({"league_id": league, "status": "completed", "year": 2026, "total_rounds": 5})).inserted_id
        assert await draft_helpers.backfill_missing_pick_rows_for_league(league) == 2 + 1 + 1
        years = {str(d): (await db.draft_picks.find_one({"draft_id": str(d)}))["year"] for d in (dated, seasonal, undated)}
        assert years == {str(dated): 2026, str(seasonal): 2025, str(undated): 2027}, "the year comes from the draft, else the league season"
        assert await db.draft_picks.count_documents({"draft_id": str(done)}) == 0
        await db.teams.insert_one({"league_id": league, "name": "Late Joiner"})
        assert await draft_helpers.backfill_missing_pick_rows_for_league(league) == 2 + 1 + 1, "only the new team's picks are added"
        assert await db.draft_picks.count_documents({"original_team_name": "Late Joiner"}) == 4
    scratch(monkeypatch, scenario)
