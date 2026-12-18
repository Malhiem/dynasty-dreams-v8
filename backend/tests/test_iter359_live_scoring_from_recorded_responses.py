"""One live-scoring poll, run through the real NHL client library against recorded schedule and box-score responses."""
import asyncio
import copy
import os
import sys
import uuid

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import live_scoring_worker as live
from nhl_recorded import recorded, serve

PLAYED_DAY = "2026-12-13"
FIRST_GAME = 2026020527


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


def schedule_for(state_today="FUT", state_played="OFF"):
    """Today has nothing in play; the previous game day holds the recorded finished games."""
    def answer(request):
        asked = str(request.url).rstrip("/").rsplit("/", 1)[-1]
        data = copy.deepcopy(recorded("schedule_recent.json"))
        data["gameWeek"] = [data["gameWeek"][0]]
        data["gameWeek"][0]["date"] = asked
        data["previousStartDate"] = PLAYED_DAY
        for game in data["gameWeek"][0]["games"]:
            game["gameState"] = state_played if asked == PLAYED_DAY else state_today
        return httpx.Response(200, json=data)
    return answer


def box_players():
    box = recorded("boxscore_final.json")["playerByGameStats"]
    return [p for side in ("homeTeam", "awayTeam") for bucket in ("forwards", "defense", "goalies") for p in box[side][bucket]]


def test_a_quiet_day_shows_the_previous_game_day_stores_the_finals_and_does_not_refetch_them(monkeypatch):
    seen = []
    serve(monkeypatch, {"/v1/schedule/": schedule_for(), "/boxscore": "boxscore_final.json"}, seen)
    emitted = []

    class Sio:
        async def emit(self, event, payload):
            emitted.append((event, payload["games_processed"]))
    skater = next(p for p in box_players() if p["position"] != "G")

    async def scenario(db):
        await db.players.insert_one({"name": "Recorded Skater", "nhl_id": skater["playerId"]})
        first = await live.run_once(db, Sio())
        boxscore_calls = len([u for u in seen if "/boxscore" in u])
        second = await live.run_once(db)
        return first, second, boxscore_calls, len([u for u in seen if "/boxscore" in u]), await db.live_scoring_finals.count_documents({}), await db.processed_games.count_documents({"state": "final"}), await db.system_state.find_one({"_id": "live_scoring"})
    first, second, calls_after_first, calls_after_second, finals, ledger, state = run(scenario)
    assert first["date"] == PLAYED_DAY and first["games_processed"] == 4 and first["players_updated"] == 4 * len(box_players())
    assert [g["state"] for g in first["games"]] == ["OFF"] * 4 and first["games"][0]["home"] == "CAR" and first["games"][0]["away_score"] is not None
    assert calls_after_first == 4 and calls_after_second == 4, "a finished game is not fetched again on the next poll"
    assert second["games_processed"] == 4 and finals == 4 and ledger == 4
    assert emitted == [("live_scoring_update", 4)] and state["latest"]["games_processed"] == 4


def test_a_game_in_progress_is_scored_but_not_filed_as_final(monkeypatch):
    serve(monkeypatch, {"/v1/schedule/": schedule_for(state_today="LIVE"), "/boxscore": "boxscore_final.json"})

    class BrokenSio:
        async def emit(self, event, payload):
            raise RuntimeError("socket gone")

    async def scenario(db):
        summary = await live.run_once(db, BrokenSio())
        return summary, await db.live_scoring_finals.count_documents({}), await db.processed_games.count_documents({})
    summary, finals, ledger = run(scenario)
    assert summary["games_processed"] == 4 and all(g["state"] == "LIVE" for g in summary["games"])
    assert finals == 0 and ledger == 0, "only finished games go in the ledger"
    assert summary["next_poll_sec"] and summary["next_poll_sec"] <= 60


def test_a_box_score_that_cannot_be_read_skips_that_game_only(monkeypatch):
    def flaky(request):
        return httpx.Response(500) if str(FIRST_GAME) in str(request.url) else httpx.Response(200, json=recorded("boxscore_final.json"))
    serve(monkeypatch, {"/v1/schedule/": schedule_for(state_today="LIVE"), "/boxscore": flaky})

    async def scenario(db):
        return await live.run_once(db)
    summary = run(scenario)
    assert summary["games_processed"] == 3 and FIRST_GAME not in {g["id"] for g in summary["games"]}


def test_when_the_nhl_cannot_be_reached_the_last_good_summary_is_kept_and_marked_stale(monkeypatch):
    serve(monkeypatch, {"/v1/schedule/": 503})

    async def scenario(db):
        await db.system_state.insert_one({"_id": "live_scoring", "latest": {"date": "2026-12-12", "games": [], "games_processed": 2, "players_updated": 40, "playoff_games": 0,
                                                                            "polled_at": "earlier", "next_poll_sec": 1800}})
        stale = await live.run_once(db)
        await db.system_state.delete_one({"_id": "live_scoring"})
        empty = await live.run_once(db)
        return stale, empty
    stale, empty = run(scenario)
    assert stale["stale"] is True and stale["error"] == "NHL data unavailable" and stale["games_processed"] == 2 and "next_poll_sec" not in stale
    assert empty["games"] == [] and empty["date"] is None and empty["stale"] is True


def test_a_missing_nhl_library_is_reported_as_unavailable_not_a_crash(monkeypatch):
    monkeypatch.setitem(sys.modules, "nhlpy", None)

    async def scenario(db):
        return await live.run_once(db)
    assert run(scenario)["stale"] is True


def test_the_live_loop_polls_at_the_pace_the_poll_asks_for_and_survives_errors(monkeypatch):
    real_sleep = asyncio.sleep
    delays, calls = [], {"n": 0}

    async def quick(seconds):
        delays.append(seconds)
        await real_sleep(0.01)

    async def fake_poll(db, sio=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return {"games_processed": 1, "next_poll_sec": 45 if calls["n"] == 2 else None}

    async def no_snapshots(db):
        return 2
    monkeypatch.setattr(live.asyncio, "sleep", quick)
    monkeypatch.setattr(live, "run_once", fake_poll)
    monkeypatch.setattr(live, "_take_weekly_tank_snapshots", no_snapshots)

    async def scenario(db):
        task = asyncio.create_task(live.live_scoring_loop(db, interval_sec=60))
        for _ in range(300):
            await real_sleep(0.01)
            if calls["n"] >= 3:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(scenario)
    assert delays[:3] == [60, 45, 60], "an error or a missing answer falls back to the normal pace"
