"""The long-running loops, each driven for one or two passes on a scratch database: they must do their job, leave a trace and survive failures."""
import asyncio
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

import ownership_snapshot_worker as snapshots
import playoff_tbd_worker as tbd
from services import commissioner_activity_rollup as commissioner_rollup
from services import daily_rollup, draft_autostart_worker


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"loops_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def drive(loop_coro, ready, seconds=8):
    """Run a never-ending loop until `ready()` is true, then stop it the way the application does at shutdown."""
    task = asyncio.create_task(loop_coro)
    try:
        for _ in range(int(seconds / 0.05)):
            await asyncio.sleep(0.05)
            if task.done() or await ready():
                break
        assert not task.done() or task.exception() is None
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# ---------------------------------------------------------------- ownership snapshots

def test_the_ownership_snapshot_records_each_players_share_once_a_day():
    async def scenario(db):
        assert await snapshots.snapshot_once(db) == {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "players": 0, "rows_upserted": 0}, "no teams, nothing to record"
        p1 = str((await db.players.insert_one({"name": "A"})).inserted_id)
        p2 = str((await db.players.insert_one({"name": "B"})).inserted_id)
        await db.teams.insert_many([{"roster": [p1]}, {"roster": [p1, p2]}, {"roster": []}, {"roster": []}])
        first = await snapshots.snapshot_once(db)
        assert (first["players"], first["rows_upserted"]) == (2, 2)
        again = await snapshots.snapshot_once(db)
        assert again["rows_upserted"] == 2 and await db.ownership_snapshots.count_documents({}) == 2, "running again the same day replaces rows"
        row = await db.ownership_snapshots.find_one({"player_id": p1})
        assert (row["global_owned"], row["global_total"], row["global_pct"]) == (2, 4, 50.0)
    run(scenario)


def test_the_snapshot_loop_takes_one_at_start_and_then_on_every_tick_and_survives_failures(monkeypatch):
    async def scenario(db):
        await db.players.insert_one({"name": "A"})
        await db.teams.insert_one({"roster": []})
        calls = []
        real = snapshots.snapshot_once
        async def flaky(database):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("database hiccup")
            return await real(database)
        monkeypatch.setattr(snapshots, "snapshot_once", flaky)
        async def three_calls():
            return len(calls) >= 2
        await drive(snapshots.ownership_snapshot_loop(db, interval_sec=0.01), three_calls)
        assert len(calls) == 2 and await db.ownership_snapshots.count_documents({}) == 1
        calls.clear()
        monkeypatch.setattr(snapshots, "snapshot_once", lambda database: (_ for _ in ()).throw(RuntimeError("down at boot")))
        async def idle():
            return False
        await drive(snapshots.ownership_snapshot_loop(db, interval_sec=0.01), idle, seconds=0.5)
    run(scenario)


# ---------------------------------------------------------------- roll-ups

def test_the_daily_rollup_loop_backfills_at_start_then_rolls_up_again_each_tick():
    async def scenario(db):
        async def ticked():
            doc = await db.daily_rollup_runs.find_one({"_id": "latest"})
            return bool(doc) and doc.get("startup") is False
        await drive(daily_rollup.daily_rollup_loop(db, interval_seconds=0.01, startup_backfill_days=2), ticked, seconds=20)
        doc = await db.daily_rollup_runs.find_one({"_id": "latest"})
        assert doc["startup"] is False and doc["reports"] and doc["finished_at"]
    run(scenario)


def test_the_daily_rollup_loop_keeps_going_when_a_pass_fails(monkeypatch):
    async def scenario(db):
        attempts = []
        async def broken(database, days_back=(0, 1)):
            attempts.append(list(days_back))
            raise RuntimeError("metrics store offline")
        monkeypatch.setattr(daily_rollup, "run_all", broken)
        async def retried():
            return len(attempts) >= 3
        await drive(daily_rollup.daily_rollup_loop(db, interval_seconds=0.01, startup_backfill_days=1), retried)
        assert attempts[0] == [0] and attempts[1] == [0, 1], "the start-up back-fill, then the regular passes"
        assert await db.daily_rollup_runs.find_one({"_id": "latest"}) is None
    run(scenario)


def test_the_commissioner_activity_rollup_loop_backfills_then_repeats(monkeypatch):
    async def scenario(db):
        async def ticked():
            doc = await db.commissioner_activity_rollup_runs.find_one({"_id": "latest"})
            return bool(doc) and doc.get("startup_backfill") is False
        await drive(commissioner_rollup.commissioner_activity_rollup_loop(db, interval_seconds=0.01, startup_backfill_days=2), ticked, seconds=20)
        doc = await db.commissioner_activity_rollup_runs.find_one({"_id": "latest"})
        assert doc["startup_backfill"] is False and "finished_at" in doc

        calls = []
        async def failing(database, days_back=None):
            calls.append(days_back)
            raise RuntimeError("offline")
        monkeypatch.setattr(commissioner_rollup, "run_rollup", failing)
        async def retried():
            return len(calls) >= 3
        await drive(commissioner_rollup.commissioner_activity_rollup_loop(db, interval_seconds=0.01, startup_backfill_days=1), retried)
    run(scenario)


# ---------------------------------------------------------------- draft auto-start

def test_the_draft_autostart_loop_leaves_a_heartbeat_even_when_a_pass_fails(monkeypatch):
    async def scenario(db):
        async def beat():
            return bool(await db.draft_autostart_runs.find_one({"_id": "latest"}))
        await drive(draft_autostart_worker.draft_autostart_loop(db, interval_seconds=3600), beat)
        ok = await db.draft_autostart_runs.find_one({"_id": "latest"})
        assert ok["error"] is None and ok["counts"]["started"] == 0
        await db.draft_autostart_runs.delete_many({})

        async def broken(database):
            raise RuntimeError("scheduler down")
        monkeypatch.setattr(draft_autostart_worker, "run_once", broken)
        await drive(draft_autostart_worker.draft_autostart_loop(db, interval_seconds=3600), beat)
        failed = await db.draft_autostart_runs.find_one({"_id": "latest"})
        assert failed["error"] == "scheduler down" and failed["counts"] == {"checked": 0, "started": 0, "skipped": 0}
    run(scenario)


# ---------------------------------------------------------------- playoff TBD deadlines

class Notices(list):
    async def __call__(self, user_id, event, title, body, league_id, link):
        self.append((user_id, event, title, body, link))


def league_doc(**fields):
    week_two_starts_tomorrow = date.today() + timedelta(days=1) - timedelta(days=7)
    return {"name": "League", "commissioner_id": "boss", "co_commissioners": ["deputy", "boss"], "season_start_date": week_two_starts_tomorrow.isoformat(),
            "matchup_length_days": 7, **fields}


def test_a_playoff_week_with_open_slots_starting_soon_warns_the_commissioners_once():
    async def scenario(db):
        lid = str((await db.leagues.insert_one(league_doc(
            playoff_custom_matchups=[{"week": 2, "matchups": [{"home": "tbd", "away": "t1"}]}, {"week": 3, "matchups": [{"home": "tbd", "away": "t2"}]},
                                     {"week": 2, "matchups": [{"home": "t3", "away": "t4"}]}, {"week": 0, "matchups": [{"home": None, "away": "t1"}]}, {"week": "x"}],
            consolation_custom_matchups=[{"week": 2, "matchups": [{"home": "t5", "away": "tbd_loser"}]}]))).inserted_id)
        notices = Notices()
        league = await db.leagues.find_one({"_id": ObjectId(lid)})
        assert await tbd._scan_league(db, league, create_notification=notices) == 4, "playoff and consolation, to the commissioner and the co-commissioner once each"
        assert {n[0] for n in notices} == {"boss", "deputy"} and {n[2] for n in notices} == {"Playoff bracket needs matchup setup", "Consolation bracket needs matchup setup"}
        assert "Week 2 starts in 1 day and has TBD slots" in notices[0][3]
        assert notices[0][4].endswith("playoff_custom_matchups-week-2")
        assert await tbd._scan_league(db, league, create_notification=notices) == 0, "pinged within the last 22 hours: not again"
        assert await db.tbd_deadline_pings.count_documents({}) == 2
    run(scenario)


def test_leagues_without_a_start_date_or_with_a_bad_one_are_ignored_and_a_failing_notifier_is_tolerated():
    async def scenario(db):
        custom = [{"week": 2, "matchups": [{"home": "tbd", "away": "x"}]}]
        notices = Notices()
        assert await tbd._scan_league(db, {**league_doc(playoff_custom_matchups=custom), "_id": ObjectId(), "season_start_date": None}, create_notification=notices) == 0
        assert await tbd._scan_league(db, {**league_doc(playoff_custom_matchups=custom), "_id": ObjectId(), "season_start_date": "soon"}, create_notification=notices) == 0
        async def failing(*args):
            raise RuntimeError("push gateway down")
        assert await tbd._scan_league(db, {**league_doc(playoff_custom_matchups=custom), "_id": ObjectId()}, create_notification=failing) == 0
        assert await db.tbd_deadline_pings.count_documents({}) == 1, "the attempt is still logged"
    run(scenario)


def test_the_deadline_loop_scans_only_leagues_with_custom_brackets():
    async def scenario(db):
        await db.leagues.insert_one(league_doc(playoff_custom_matchups=[{"week": 2, "matchups": [{"home": "tbd", "away": "x"}]}]))
        await db.leagues.insert_one(league_doc(name="Plain"))
        notices = Notices()
        async def warned():
            return len(notices) >= 2
        await drive(tbd.tbd_deadline_loop(db, notices, interval_seconds=3600), warned)
        assert len(notices) == 2
    run(scenario)
