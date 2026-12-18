"""How often the live scoring worker looks at the NHL API: fast while a game is on, rare when nothing is, and a
finished game is fetched again every 3 hours for 24 hours (for next-day stat corrections), then left alone.

The NHL client is replaced by a fake that returns only the schedule fields the worker already reads
(`id`, `gameType`, `gameState`, `startTimeUTC`, team abbreviations); no request leaves the machine.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import live_scoring_worker
from services.live_scoring_schedule import (
    FAST_POLL_SEC, IDLE_POLL_SEC, first_final_time, next_poll_delay, should_refetch_finished,
)

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)


def _game(state, start=None, **extra):
    row = {"gameState": state, **extra}
    if start is not None:
        row["startTimeUTC"] = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    return row


# ---------------------------------------------------------------- when to poll next

def test_nothing_on_today_means_a_slow_poll():
    assert next_poll_delay([], NOW) == IDLE_POLL_SEC
    assert next_poll_delay([_game("FINAL", NOW - timedelta(hours=5))], NOW) == IDLE_POLL_SEC


@pytest.mark.parametrize("state", ["PRE", "LIVE", "CRIT"])
def test_a_game_in_play_means_a_poll_every_minute(state):
    games = [_game("FUT", NOW + timedelta(hours=5)), _game(state, NOW - timedelta(minutes=30))]
    assert next_poll_delay(games, NOW) == FAST_POLL_SEC


def test_the_worker_sleeps_until_ten_minutes_before_the_next_start_but_never_past_the_idle_interval():
    assert next_poll_delay([_game("FUT", NOW + timedelta(minutes=25))], NOW) == 15 * 60
    assert next_poll_delay([_game("FUT", NOW + timedelta(hours=6))], NOW) == IDLE_POLL_SEC
    assert next_poll_delay([_game("FUT", NOW + timedelta(minutes=4))], NOW) == FAST_POLL_SEC, "inside the lead time: fast"
    assert next_poll_delay([_game("FUT", NOW - timedelta(minutes=2))], NOW) == FAST_POLL_SEC, "overdue start: fast"


def test_the_earliest_upcoming_game_sets_the_pace_and_finished_games_are_ignored():
    games = [_game("FINAL", NOW - timedelta(hours=3)), _game("FUT", NOW + timedelta(hours=3)), _game("FUT", NOW + timedelta(minutes=20))]
    assert next_poll_delay(games, NOW) == 10 * 60


def test_games_with_a_missing_or_unreadable_start_time_do_not_break_the_schedule():
    games = [_game("FUT"), {"gameState": "FUT", "startTimeUTC": "soon"}, {"gameState": "FUT", "startTimeUTC": 12345}]
    assert next_poll_delay(games, NOW) == IDLE_POLL_SEC
    assert next_poll_delay([{"gameState": "FUT", "startTimeUTC": "2026-12-14T18:30:00"}], NOW) == 20 * 60, "no zone means UTC"


# ---------------------------------------------------------------- finished games

def test_a_finished_game_is_fetched_when_new_then_every_three_hours_for_a_day():
    ended = NOW - timedelta(hours=10)
    record = lambda last: {"first_final_at": ended, "last_checked_at": last}
    assert should_refetch_finished(None, NOW) is True
    assert should_refetch_finished(record(NOW - timedelta(hours=1)), NOW) is False
    assert should_refetch_finished(record(NOW - timedelta(hours=3)), NOW) is True
    assert should_refetch_finished(record(NOW - timedelta(hours=8)), NOW) is True


def test_a_finished_game_is_left_alone_after_24_hours():
    record = {"first_final_at": NOW - timedelta(hours=24), "last_checked_at": NOW - timedelta(hours=9)}
    assert should_refetch_finished(record, NOW) is False
    assert should_refetch_finished({**record, "first_final_at": NOW - timedelta(hours=23, minutes=59)}, NOW) is True


def test_a_record_with_no_usable_dates_is_fetched_again_and_mongo_naive_dates_are_read_as_utc():
    assert should_refetch_finished({"game": {}}, NOW) is True
    naive = {"first_final_at": (NOW - timedelta(hours=5)).replace(tzinfo=None), "last_checked_at": (NOW - timedelta(hours=4)).replace(tzinfo=None)}
    assert should_refetch_finished(naive, NOW) is True


def test_when_a_game_ended_is_bounded_by_its_start_time():
    start = NOW - timedelta(hours=30)
    assert first_final_time(_game("FINAL", start), NOW) == start + timedelta(hours=4), "first seen a day later: not 'just now'"
    recent = NOW - timedelta(hours=3)
    assert first_final_time(_game("FINAL", recent), NOW) == NOW
    assert first_final_time(_game("FINAL"), NOW) == NOW


# ---------------------------------------------------------------- the worker, with a fake NHL client

class FakeNhl:
    """Stands in for nhlpy.NHLClient; counts boxscore fetches per game."""
    games: list = []
    boxscores: list = []
    schedule_error = None

    def __init__(self):
        outer = FakeNhl

        class Schedule:
            def daily_schedule(self, date=None):
                if outer.schedule_error:
                    raise outer.schedule_error
                return {"date": "2026-12-14", "games": outer.games, "previousStartDate": None}

        class GameCenter:
            def boxscore(self, game_id):
                outer.boxscores.append(game_id)
                return {"awayTeam": {"score": 2}, "homeTeam": {"score": 3}}

        self.schedule, self.game_center = Schedule(), GameCenter()


def _nhl_game(gid, state, start):
    return {"id": gid, "gameType": 2, "gameState": state, "startTimeUTC": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "awayTeam": {"abbrev": "TOR"}, "homeTeam": {"abbrev": "MTL"}}


def _run(monkeypatch, steps):
    """Run `steps(db)` (an async function) against a scratch database with the fake NHL client installed."""
    import nhlpy
    monkeypatch.setattr(nhlpy, "NHLClient", FakeNhl)
    recorded = []

    async def fake_record(db, game, date, players):
        recorded.append(game["id"])

    monkeypatch.setattr("services.game_catchup.record_game", fake_record)
    FakeNhl.boxscores, FakeNhl.games, FakeNhl.schedule_error = [], [], None

    async def run():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        scratch = client[f"livesched_test_{uuid.uuid4().hex[:10]}"]
        try:
            return await steps(scratch)
        finally:
            await client.drop_database(scratch.name)
            client.close()

    result = asyncio.run(run())
    return result, recorded


def test_a_finished_game_is_not_fetched_on_every_poll_but_stays_in_the_summary(monkeypatch):
    now = datetime.now(timezone.utc)

    async def steps(db):
        FakeNhl.games = [_nhl_game(1, "FINAL", now - timedelta(hours=6)), _nhl_game(2, "LIVE", now - timedelta(hours=1))]
        first = await live_scoring_worker.run_once(db)
        second = await live_scoring_worker.run_once(db)
        return first, second, FakeNhl.boxscores[:], await db.live_scoring_finals.count_documents({})

    (first, second, fetched, rows), recorded = _run(monkeypatch, steps)
    assert fetched == [1, 2, 2], "the finished game once; the live game on both polls"
    assert first["games_processed"] == second["games_processed"] == 2
    assert [g["id"] for g in second["games"]] == [1, 2] and second["games"][0]["home_score"] == 3, "its score is still shown"
    assert rows == 1 and recorded == [1], "only finished games are remembered and handed to the catch-up ledger once"
    assert first["next_poll_sec"] == second["next_poll_sec"] == FAST_POLL_SEC


def test_a_finished_game_is_fetched_again_after_three_hours_and_never_after_a_day(monkeypatch):
    now = datetime.now(timezone.utc)

    async def steps(db):
        FakeNhl.games = [_nhl_game(7, "FINAL", now - timedelta(hours=8))]
        await live_scoring_worker.run_once(db)
        await db.live_scoring_finals.update_one({"_id": 7}, {"$set": {"last_checked_at": now - timedelta(hours=4)}})
        await live_scoring_worker.run_once(db)
        after_three_hours = FakeNhl.boxscores[:]
        await db.live_scoring_finals.update_one({"_id": 7}, {"$set": {"first_final_at": now - timedelta(hours=25),
                                                                      "last_checked_at": now - timedelta(hours=10)}})
        await live_scoring_worker.run_once(db)
        return after_three_hours, FakeNhl.boxscores[:]

    (after_three_hours, after_a_day), _ = _run(monkeypatch, steps)
    assert after_three_hours == [7, 7]
    assert after_a_day == [7, 7], "past 24 hours the game is never fetched again"


def test_a_quiet_day_slows_the_worker_down(monkeypatch):
    now = datetime.now(timezone.utc)

    async def steps(db):
        FakeNhl.games = [_nhl_game(3, "FINAL", now - timedelta(hours=7)), _nhl_game(4, "FUT", now + timedelta(hours=2))]
        return await live_scoring_worker.run_once(db)

    summary, _ = _run(monkeypatch, steps)
    assert summary["next_poll_sec"] == IDLE_POLL_SEC


def test_a_failed_schedule_fetch_returns_the_last_summary_marked_stale_and_retries_at_the_normal_pace(monkeypatch):
    async def steps(db):
        await db.system_state.insert_one({"_id": "live_scoring", "latest": {"date": "2026-12-13", "games": [], "games_processed": 4,
                                                                           "players_updated": 90, "playoff_games": 0,
                                                                           "polled_at": "x", "next_poll_sec": 1800}})
        FakeNhl.schedule_error = RuntimeError("NHL is down")
        return await live_scoring_worker.run_once(db)

    summary, _ = _run(monkeypatch, steps)
    assert summary["stale"] is True and summary["error"] == "NHL data unavailable" and summary["games_processed"] == 4
    assert "next_poll_sec" not in summary, "an old slow cadence must not stick when the poll failed"


# ---------------------------------------------------------------- the loop sleeps as told

class _Stop(BaseException):
    pass


def _sleeps_after_one_poll(monkeypatch, run_once):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        raise _Stop()

    async def no_snapshots(_db):
        return 0

    monkeypatch.setattr(live_scoring_worker, "run_once", run_once)
    monkeypatch.setattr(live_scoring_worker, "_take_weekly_tank_snapshots", no_snapshots)
    monkeypatch.setattr(live_scoring_worker.asyncio, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        asyncio.run(live_scoring_worker.live_scoring_loop(None, None, interval_sec=60))
    return slept


def test_the_loop_sleeps_for_the_time_the_poll_asked_for(monkeypatch):
    async def poll(_db, _sio):
        return {"games_processed": 0, "next_poll_sec": 1234}

    assert _sleeps_after_one_poll(monkeypatch, poll) == [1234]


def test_the_loop_falls_back_to_the_normal_interval_when_the_poll_names_no_time_or_crashes(monkeypatch):
    async def no_time(_db, _sio):
        return {"games_processed": 0}

    async def crash(_db, _sio):
        raise RuntimeError("poll blew up")

    assert _sleeps_after_one_poll(monkeypatch, no_time) == [60]
    assert _sleeps_after_one_poll(monkeypatch, crash) == [60]
