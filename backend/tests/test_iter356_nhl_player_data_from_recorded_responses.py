"""Player bio backfill and draft-class prospect import, run against recorded NHL responses."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import player_data_backfill_worker as backfill
from nhl_recorded import recorded, serve
from services import prospect_backfill

MCDAVID = 8478402


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"nhl_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


# ------------------------------------------------------------------ bio backfill

def test_age_comes_from_the_birth_date_and_bad_values_give_nothing():
    today = datetime.now(timezone.utc)
    born = today.replace(year=today.year - 30, tzinfo=None) - timedelta(days=2)
    assert backfill._age_from_birth_date(born.date().isoformat()) == 30
    assert backfill._age_from_birth_date(born.isoformat() + "Z") == 30
    assert backfill._age_from_birth_date(None) is None and backfill._age_from_birth_date("garbage") is None


def test_a_recorded_landing_page_fills_birth_date_age_country_and_career_games(monkeypatch):
    serve(monkeypatch, {f"/v1/player/{MCDAVID}/landing": "landing_mcdavid.json"})

    async def scenario(db):
        await db.players.insert_one({"name": "Connor McDavid", "nhl_id": MCDAVID})
        player = await db.players.find_one({"nhl_id": MCDAVID})
        async with httpx.AsyncClient() as http:
            changed = await backfill._process_player(http, db, player)
        return changed, await db.players.find_one({"nhl_id": MCDAVID})
    changed, row = run(scenario)
    landing = recorded("landing_mcdavid.json")
    assert changed is True
    assert row["birth_date"] == landing["birthDate"] and row["birth_country"] == landing["birthCountry"]
    assert row["career_games_played"] == landing["careerTotals"]["regularSeason"]["gamesPlayed"] and row["age"] >= 28
    assert row["nhl_data_synced_at"]


def test_a_player_without_a_usable_id_or_page_is_left_alone(monkeypatch):
    serve(monkeypatch, {"/landing": 404})

    async def scenario(db):
        async with httpx.AsyncClient() as http:
            no_id = await backfill._process_player(http, db, {"_id": 1, "nhl_id": None})
            negative = await backfill._process_player(http, db, {"_id": 2, "nhl_id": -5})
            missing = await backfill._process_player(http, db, {"_id": 3, "nhl_id": 99})
        return no_id, negative, missing
    assert run(scenario) == (False, False, False)
    serve(monkeypatch, {"/landing": {"firstName": {"default": "Nobody"}}})

    async def empty_page(db):
        async with httpx.AsyncClient() as http:
            return await backfill._process_player(http, db, {"_id": 4, "nhl_id": 99})
    assert run(empty_page) is False, "a page with nothing we store changes nothing"
    serve(monkeypatch, {"/landing": httpx.ConnectError("offline")})

    async def offline(db):
        async with httpx.AsyncClient() as http:
            return await backfill._fetch_player(http, 99)
    assert run(offline) is None


def test_a_pass_only_visits_players_with_gaps_or_old_syncs_and_keeps_going_after_a_failure(monkeypatch):
    def landing(request):
        return httpx.Response(500) if f"/{MCDAVID + 1}/" in str(request.url) else httpx.Response(200, json=recorded("landing_mcdavid.json"))
    serve(monkeypatch, {"/landing": landing})
    fresh = datetime.now(timezone.utc)

    async def scenario(db):
        complete = {"birth_date": "1997-01-13", "career_games_played": 800, "nhl_data_synced_at": fresh}
        await db.players.insert_many([
            {"name": "Needs data", "nhl_id": MCDAVID},
            {"name": "Page is down", "nhl_id": MCDAVID + 1},
            {"name": "Up to date", "nhl_id": MCDAVID + 2, **complete},
            {"name": "Stale", "nhl_id": MCDAVID + 3, **{**complete, "nhl_data_synced_at": fresh - timedelta(days=3)}},
            {"name": "Prospect", "nhl_id": 5, "player_type": "prospect"},
            {"name": "Synthetic", "nhl_id": -9},
        ])
        first = await backfill.backfill_once(db)
        second = await backfill.backfill_once(db, stale_after=timedelta(days=30))
        return first, second
    first, second = run(scenario)
    assert first == {"checked": 3, "updated": 2}
    assert second["checked"] == 1, "only the player whose page was down still has gaps"


def test_a_pass_with_nothing_stale_is_skipped(monkeypatch):
    serve(monkeypatch, {})

    async def scenario(db):
        return await backfill.backfill_once(db)
    assert run(scenario) == {"checked": 0, "updated": 0}


def test_the_backfill_loop_survives_a_failed_pass_and_stops_on_shutdown(monkeypatch):
    real_sleep = asyncio.sleep
    calls = {"n": 0}

    async def quick(seconds):
        await real_sleep(0.01)

    async def flaky(db, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return {"checked": 0, "updated": 0}
    monkeypatch.setattr(backfill.asyncio, "sleep", quick)
    monkeypatch.setattr(backfill, "backfill_once", flaky)

    async def scenario():
        task = asyncio.create_task(backfill.player_data_backfill_loop(None, interval_sec=1))
        for _ in range(300):
            await real_sleep(0.01)
            if calls["n"] >= 3:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert calls["n"] >= 3


# ------------------------------------------------------------------ draft-class prospects

def test_a_recorded_draft_pick_becomes_a_prospect_with_a_stable_synthetic_id():
    pick = recorded("draft_picks_2025.json")["picks"][0]
    doc = prospect_backfill._normalize_pick(pick, 2025)
    assert doc["name"] == "Matthew Schaefer" and doc["position"] == "D" and doc["player_type"] == "prospect"
    assert doc["nhl_id"] == prospect_backfill._synthetic_nhl_id(2025, 1) == -4_025_001
    assert doc["team_name"] == "OHL · Erie" and doc["drafted_by_team"] == "NYI" and doc["drafted_by_team_name"] == "New York Islanders"
    assert doc["draft_year"] == 2025 and doc["draft_round"] == 1 and doc["draft_pick_overall"] == 1 and doc["season"] == "2024-2025" and doc["minor_eligible"] is True
    bare = prospect_backfill._normalize_pick({"overallPick": 7}, 2024)
    assert bare["team_name"] == "Amateur" and bare["position"] == "F" and bare["name"] == ""


def test_importing_draft_classes_adds_new_prospects_refreshes_known_ones_and_survives_a_failed_year(monkeypatch):
    serve(monkeypatch, {"/draft/picks/2025/all": "draft_picks_2025.json", "/draft/picks/2024/all": 500})

    async def scenario(db):
        first = await prospect_backfill.backfill_prospects(db, years=(2025, 2024))
        await db.players.update_one({"draft_pick_overall": 1}, {"$set": {"team": "changed"}})
        second = await prospect_backfill.backfill_prospects(db, years=(2025,))
        return first, second, await db.players.find_one({"draft_pick_overall": 1}), await db.players.count_documents({})
    first, second, top, total = run(scenario)
    assert first["per_year"]["2025"] == {"fetched": 40, "inserted": 40, "updated": 0}
    assert first["per_year"]["2024"] == {"fetched": 0, "inserted": 0, "updated": 0} and first["inserted_total"] == 40
    assert second["per_year"]["2025"]["inserted"] == 0 and second["updated_total"] >= 1
    assert top["team"] == "Erie", "the refresh restores the feed's value"
    assert total == 40
