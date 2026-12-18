"""Game catch-up and stat-correction re-reads, run through the real NHL client library against recorded responses."""
import asyncio
import copy
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from nhl_recorded import recorded, serve
from services import game_catchup

GAME = 2026020527
DAY = date(2026, 12, 13)
TODAY = date(2026, 12, 14)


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


def boxscore_players():
    box = recorded("boxscore_final.json")["playerByGameStats"]
    return [p for side in ("homeTeam", "awayTeam") for bucket in ("forwards", "defense", "goalies") for p in box[side][bucket]]


async def start_after_previous_day(db):
    await db.system_state.insert_one({"_id": "game_catchup", "through": (DAY - timedelta(days=1)).isoformat()})


def test_a_recorded_day_is_read_stored_and_the_cursor_moves_on(monkeypatch):
    serve(monkeypatch, {"/v1/schedule/": "schedule_recent.json", "/boxscore": "boxscore_final.json"})
    skater = next(p for p in boxscore_players() if p["position"] != "G")

    async def scenario(db):
        await start_after_previous_day(db)
        await db.players.insert_one({"name": "Recorded Skater", "nhl_id": skater["playerId"]})
        summary = await game_catchup.catch_up(db, today=TODAY, pause=0)
        return summary, await db.players.find_one({"nhl_id": skater["playerId"]}), await db.games.count_documents({}), await db.processed_games.find({}).to_list(10), await db.system_state.find_one({"_id": "game_catchup"})
    summary, player, games, ledger, state = run(scenario)
    assert summary["games"] == 4 and summary["days"] == 1 and summary["through"] == DAY.isoformat() and summary["caught_up"] is True
    assert summary["players"] == 4 * len(boxscore_players()) and summary["failed"] == [] and summary["waiting_on"] == []
    assert str(GAME) in (player.get("live_stats") or {}) or player.get("live_stats"), "the player's game line is stored"
    assert games == 4 and len([r for r in ledger if r["state"] == "final"]) == 4
    assert state["through"] == DAY.isoformat() and state["latest"]["games"] == 4


def test_games_whose_box_score_cannot_be_read_are_retried_and_hold_the_cursor(monkeypatch):
    """Three of the day's four games have no recorded box score, so the NHL answers 404 for them."""
    serve(monkeypatch, {"/v1/schedule/": "schedule_recent.json", f"/gamecenter/{GAME}/boxscore": "boxscore_final.json"})

    async def scenario(db):
        await start_after_previous_day(db)
        first = await game_catchup.catch_up(db, today=TODAY, pause=0)
        held = (await db.system_state.find_one({"_id": "game_catchup"})).get("through")
        rows = {r["_id"]: r async for r in db.processed_games.find({})}
        serve(monkeypatch, {"/v1/schedule/": "schedule_recent.json", "/boxscore": "boxscore_final.json"})
        second = await game_catchup.catch_up(db, today=TODAY, pause=0)
        return first, held, rows, second
    first, held, rows, second = run(scenario)
    assert first["games"] == 1 and len(first["failed"]) == 3 and {f["attempts"] for f in first["failed"]} == {1}
    assert held == (DAY - timedelta(days=1)).isoformat(), "the day is not marked done while games are missing"
    assert rows[GAME]["state"] == "final" and sum(1 for r in rows.values() if r["state"] == "failed") == 3
    assert second["games"] == 3 and second["failed"] == [] and second["through"] == DAY.isoformat() and second["caught_up"] is True


def test_an_unfinished_game_holds_the_cursor_unless_it_is_old_or_postponed(monkeypatch):
    live = copy.deepcopy(recorded("schedule_recent.json"))
    live["gameWeek"][0]["games"][1]["gameState"] = "LIVE"
    live["gameWeek"][0]["games"][2]["gameState"] = "FUT"
    live["gameWeek"][0]["games"][2]["gameScheduleState"] = "PPD"
    serve(monkeypatch, {"/v1/schedule/": live, "/boxscore": "boxscore_final.json"})

    async def scenario(db):
        await start_after_previous_day(db)
        return await game_catchup.catch_up(db, today=TODAY, pause=0)
    summary = run(scenario)
    assert summary["waiting_on"] == [{"game_id": live["gameWeek"][0]["games"][1]["id"], "date": DAY.isoformat(), "state": "LIVE"}]
    assert summary["games"] == 2 and summary["through"] == (DAY - timedelta(days=1)).isoformat() and summary["caught_up"] is False


def test_a_schedule_the_nhl_cannot_provide_stops_the_run_and_a_caught_up_run_makes_no_calls(monkeypatch):
    seen = []
    serve(monkeypatch, {"/v1/schedule/": 500}, seen)

    async def scenario(db):
        await start_after_previous_day(db)
        broken = await game_catchup.catch_up(db, today=TODAY, pause=0)
        calls_before = len(seen)
        await db.system_state.update_one({"_id": "game_catchup"}, {"$set": {"through": DAY.isoformat()}})
        idle = await game_catchup.catch_up(db, today=TODAY, pause=0)
        return broken, idle, calls_before, len(seen)
    broken, idle, before, after = run(scenario)
    assert broken["days"] == 0 and broken["games"] == 0 and broken["through"] == (DAY - timedelta(days=1)).isoformat() and broken["caught_up"] is False
    assert idle["caught_up"] is True and after == before, "nothing left to do, so the NHL is not called"


def test_a_long_gap_is_worked_off_a_few_days_at_a_time(monkeypatch):
    serve(monkeypatch, {"/v1/schedule/": "schedule_recent.json", "/boxscore": "boxscore_final.json"})

    async def scenario(db):
        await db.system_state.insert_one({"_id": "game_catchup", "through": "2026-12-01"})
        return await game_catchup.catch_up(db, today=date(2026, 12, 20), max_days=3, pause=0)
    summary = run(scenario)
    assert summary["days"] == 3 and summary["through"] == "2026-12-04" and summary["caught_up"] is False


def test_the_first_ever_run_starts_at_the_first_of_october_of_the_current_season():
    assert game_catchup.season_floor(date(2026, 12, 14)) == date(2026, 10, 1)
    assert game_catchup.season_floor(date(2027, 3, 1)) == date(2026, 10, 1)


# ------------------------------------------------------------------ re-reading finished games

def changed_box(extra_goals):
    box = copy.deepcopy(recorded("boxscore_final.json"))
    for side in ("homeTeam", "awayTeam"):
        for p in box["playerByGameStats"][side]["forwards"][:1]:
            p["goals"] = (p.get("goals") or 0) + extra_goals
    return box


def test_a_stat_correction_after_the_final_horn_is_applied_once_and_counted(monkeypatch):
    now = datetime.now(timezone.utc)
    serve(monkeypatch, {"/gamecenter/": changed_box(1)})
    skaters = [p for p in boxscore_players() if p["position"] != "G"]

    async def scenario(db):
        await db.players.insert_many([{"name": f"S{i}", "nhl_id": p["playerId"]} for i, p in enumerate(skaters)])
        await db.processed_games.insert_one({"_id": GAME, "state": "final", "date": TODAY.isoformat(), "game_type": 2, "checked_at": now - timedelta(hours=7)})
        await db.processed_games.insert_one({"_id": 1, "state": "final", "date": "2020-01-01", "checked_at": now - timedelta(hours=7)})
        first = await game_catchup.recheck_recent(db, today=TODAY, pause=0, now=now)
        again = await game_catchup.recheck_recent(db, today=TODAY, pause=0, now=now)
        row = await db.processed_games.find_one({"_id": GAME})
        return first, again, row
    first, again, row = run(scenario)
    assert first["games_checked"] == 1 and first["games_corrected"] == 1 and first["players_corrected"] >= 1 and first["failed"] == 0
    assert again["games_checked"] == 0, "it was just checked, and the old game is outside the window"
    assert row["rechecks"] == 1


def test_a_recheck_whose_box_score_is_unavailable_is_counted_as_failed(monkeypatch):
    now = datetime.now(timezone.utc)
    serve(monkeypatch, {"/gamecenter/": 500})

    async def scenario(db):
        await db.processed_games.insert_one({"_id": GAME, "state": "final", "date": TODAY.isoformat(), "checked_at": now - timedelta(hours=7)})
        return await game_catchup.recheck_recent(db, today=TODAY, pause=0, now=now)
    summary = run(scenario)
    assert summary["failed"] == 1 and summary["games_checked"] == 0


# ------------------------------------------------------------------ the loop

def test_the_catch_up_loop_keeps_going_through_errors_and_shuts_down_cleanly(monkeypatch):
    real_sleep = asyncio.sleep
    calls = {"catch_up": 0, "recheck": 0}

    async def quick(seconds):
        await real_sleep(0.01)

    async def fake_catch_up(db, **kwargs):
        calls["catch_up"] += 1
        if calls["catch_up"] == 1:
            raise RuntimeError("boom")
        return {"games": 2, "days": 1, "through": "2026-12-13", "failed": [], "caught_up": calls["catch_up"] > 3}

    async def fake_recheck(db, **kwargs):
        calls["recheck"] += 1
        return {}
    monkeypatch.setattr(game_catchup.asyncio, "sleep", quick)
    monkeypatch.setattr(game_catchup, "catch_up", fake_catch_up)
    monkeypatch.setattr(game_catchup, "recheck_recent", fake_recheck)
    monkeypatch.setattr(game_catchup, "BACKFILL_PAUSE_SEC", 0)

    async def scenario(db):
        task = asyncio.create_task(game_catchup.game_catchup_loop(db, interval_sec=1, first_delay=0))
        for _ in range(400):
            await real_sleep(0.01)
            if calls["catch_up"] >= 4:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(scenario)
    assert calls["catch_up"] >= 4 and calls["recheck"] >= 1
