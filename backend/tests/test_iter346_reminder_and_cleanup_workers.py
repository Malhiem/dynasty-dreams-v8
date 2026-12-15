"""Background workers on a scratch database: lock/draft/deadline reminders and the trade-block clean-up."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from services import notification_worker as reminders
from services import trade_block_cleanup_worker as cleanup

NOW = datetime.now(timezone.utc)


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"worker_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


class Sent(list):
    def __bool__(self):          # the worker skips sending when given a falsy notifier, so an empty recorder must still count
        return True

    async def __call__(self, user_id, event, title, body, league_id, link, reason=None):
        self.append({"user": user_id, "event": event, "title": title, "body": body, "league": league_id, "link": link, "reason": reason})


async def league(db, **fields):
    return str((await db.leagues.insert_one({"name": "League", **fields})).inserted_id)


async def team(db, league_id, owner, co=(), lineup=None, roster=()):
    return str((await db.teams.insert_one({"league_id": league_id, "name": f"T-{owner}", "owner_id": owner, "co_owner_ids": list(co),
                                           "lineup": lineup or {}, "roster": list(roster)})).inserted_id)


# ---------------------------------------------------------------- pure helpers

def test_lineup_problems_are_empty_or_foreign_active_slots_only():
    problem = reminders._has_lineup_problem
    assert problem({}) is False
    assert problem({"roster": ["a"], "lineup": {"a": {"section": "forward"}}}) is False
    assert problem({"roster": ["a"], "lineup": {"b": {"section": "forward"}}}) is True, "a slot holds someone who is not on the roster"
    assert problem({"roster": [], "lineup": {"": {"section": "defense"}}}) is True
    assert problem({"roster": [], "lineup": {"x": {"section": "bench"}, "y": {"section": "IR"}, "z": {"section": "minors"}}}) is False
    assert problem({"roster": ["a"], "lineup": {"x": "not a slot"}}) is False


def test_junk_leagues_never_get_reminders():
    skip = reminders._is_skippable_league
    assert skip(None) and skip({"archived": True}) and skip({"status": "Archived"}) and skip({"name": "TEST_x"})
    assert skip({"name": "Real league"}) is False
    assert reminders._parse_iso(None) is None and reminders._parse_iso("junk") is None
    assert reminders._parse_iso(datetime(2026, 1, 1)).tzinfo is not None
    assert reminders._parse_iso("2026-01-01T00:00:00Z").tzinfo is not None


# ---------------------------------------------------------------- reminders

def test_a_lineup_lock_in_the_window_reminds_everyone_once_and_flags_broken_lineups():
    async def scenario(db):
        lid = await league(db, matchup_lock_at=(NOW + timedelta(hours=2)).isoformat())
        broken = await team(db, lid, "u1", co=["u2"], lineup={"ghost": {"section": "forward"}}, roster=["p"])
        await team(db, lid, "u3", lineup={"p": {"section": "forward"}}, roster=["p"])
        sent = Sent()
        first = await reminders.run_once(db, sent)
        assert first == {"lineup_lock_reminders": 3, "lineup_problems": 2, "reminders_important": 0}
        lock = [s for s in sent if s["event"] == reminders.EVT_LINEUP_LOCK_REMINDER]
        assert {s["user"] for s in lock} == {"u1", "u2", "u3"} and "~1" in lock[0]["body"] and lock[0]["link"] == "/rosters"
        fixes = [s for s in sent if s["event"] == reminders.EVT_LINEUP_PROBLEM]
        assert {s["user"] for s in fixes} == {"u1", "u2"} and fixes[0]["link"] == f"/teams/{broken}" and fixes[0]["reason"]["team_id"] == broken
        assert await reminders.run_once(db, Sent()) == {"lineup_lock_reminders": 0, "lineup_problems": 0, "reminders_important": 0}, "nothing fires twice"
    run(scenario)


@pytest.mark.parametrize("offset", [timedelta(minutes=5), timedelta(hours=6), timedelta(hours=-1)])
def test_a_lock_that_is_too_close_too_far_or_past_sends_nothing(offset):
    async def scenario(db):
        lid = await league(db, matchup_lock_at=(NOW + offset).isoformat())
        await team(db, lid, "u1", lineup={"ghost": {"section": "forward"}})
        sent = Sent()
        assert sum((await reminders.run_once(db, sent)).values()) == 0 and len(sent) == 0
    run(scenario)


def test_drafts_trade_deadlines_and_season_starts_within_a_day_send_one_reminder_each():
    async def scenario(db):
        lid = await league(db, trade_deadline_at=(NOW + timedelta(hours=5)).isoformat(), season_start_at=NOW + timedelta(hours=30))
        await team(db, lid, "u1", co=["u2"])
        await db.drafts.insert_many([
            {"league_id": lid, "name": "Entry draft", "status": "scheduled", "scheduled_time": (NOW + timedelta(hours=3)).isoformat()},
            {"league_id": lid, "name": "Too late", "status": "scheduled", "scheduled_time": (NOW + timedelta(days=3)).isoformat()},
            {"league_id": lid, "name": "Under way", "status": "active", "scheduled_time": (NOW + timedelta(hours=1)).isoformat()},
            {"league_id": lid, "name": "Past", "status": "scheduled", "scheduled_time": (NOW - timedelta(hours=1)).isoformat()},
            {"league_id": lid, "name": "No date", "status": "scheduled", "scheduled_time": "someday"},
        ])
        junk = await league(db, name="TEST_junk", trade_deadline_at=(NOW + timedelta(hours=2)).isoformat())
        await team(db, junk, "u9")
        await db.drafts.insert_one({"league_id": junk, "name": "Junk draft", "status": "scheduled", "scheduled_time": (NOW + timedelta(hours=2)).isoformat()})
        sent = Sent()
        counts = await reminders.run_once(db, sent)
        assert counts["reminders_important"] == 4, "2 recipients x (the draft + the trade deadline)"
        titles = sorted({s["title"] for s in sent})
        assert titles == ["Draft starting soon", "Trade deadline approaching"]
        assert all(s["user"] in ("u1", "u2") for s in sent), "junk leagues are skipped"
        draft = next(s for s in sent if s["title"] == "Draft starting soon")
        assert "Entry draft" in draft["body"] and draft["link"] == "/draft-room" and draft["reason"]["milestone"] == "draft"
        assert (await reminders.run_once(db, Sent()))["reminders_important"] == 0
    run(scenario)


def test_a_worker_failure_does_not_stop_the_other_recipients():
    async def scenario(db):
        lid = await league(db, season_start_at=(NOW + timedelta(hours=2)).isoformat())
        await team(db, lid, "u1")
        await team(db, lid, "u2")
        seen = []
        async def flaky(user_id, event, title, body, league_id, link):      # an older stub that takes no `reason`
            seen.append(user_id)
            if user_id == "u1":
                raise RuntimeError("push down")
        counts = await reminders.run_once(db, flaky)
        assert sorted(seen) == ["u1", "u2"] and counts["reminders_important"] == 2
        assert await reminders._emit_to_recipients(None, ["u1"], "e", "t", "b", "l", "/x") is None
    run(scenario)


def test_the_loop_leaves_a_heartbeat_with_counts_or_the_error():
    async def scenario(db):
        lid = await league(db, season_start_at=(NOW + timedelta(hours=2)).isoformat())
        await team(db, lid, "u1")
        async def one_pass(create):
            task = asyncio.create_task(reminders.notification_worker_loop(db, create, interval_seconds=3600))
            for _ in range(100):
                await asyncio.sleep(0.05)
                if await db.notification_worker_runs.find_one({"_id": "latest"}):
                    break
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return await db.notification_worker_runs.find_one({"_id": "latest"})
        beat = await one_pass(Sent())
        assert beat["counts"]["reminders_important"] == 1 and beat["error"] is None and beat["finished_at"] >= beat["started_at"]
        await db.notification_worker_runs.delete_many({})
        await db.notification_worker_state.delete_many({})
        class BrokenDb:
            def __getattr__(self, name):
                if name == "notification_worker_runs":
                    return db.notification_worker_runs
                raise RuntimeError("database offline")
        task = asyncio.create_task(reminders.notification_worker_loop(BrokenDb(), Sent(), interval_seconds=3600))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if await db.notification_worker_runs.find_one({"_id": "latest"}):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        failed = await db.notification_worker_runs.find_one({"_id": "latest"})
        assert failed["error"] == "database offline" and failed["counts"]["reminders_important"] == 0
    run(scenario)


# ---------------------------------------------------------------- trade-block clean-up

def test_the_trade_block_clean_up_restores_names_and_removes_unrecoverable_rows():
    async def scenario(db):
        lid = "league-1"
        pid = str((await db.players.insert_one({"name": "Real Player", "position": "LW", "team": "TOR", "goals": 5, "assists": 6, "points": 11, "plus_minus": 1,
                                                 "games_played": 10, "age": 24})).inserted_id)
        rows = await db.trade_block.insert_many([
            {"league_id": lid, "item_type": "player", "player_id": pid, "name": ""},
            {"league_id": lid, "item_type": "player", "player_id": pid},
            {"league_id": lid, "item_type": "player", "player_id": str(ObjectId()), "name": None},
            {"league_id": lid, "item_type": "player", "player_id": "not-an-id"},
            {"league_id": lid, "item_type": "player"},
            {"league_id": lid, "item_type": "pick", "pick_year": 2027, "pick_round": 2, "pick_number": 14},
            {"league_id": lid, "item_type": "pick", "pick_year": 2028, "pick_round": 1},
            {"league_id": lid, "item_type": "pick"},
            {"league_id": lid, "item_type": "player", "player_id": pid, "name": "Already named"},
        ])
        counts = await cleanup.run_once(db)
        assert counts == {"checked": 8, "backfilled": 4, "pruned": 4, "skipped": 0}
        restored = [r async for r in db.trade_block.find({"name": "Real Player"})]
        assert len(restored) == 2 and all((r["position"], r["nhl_team"], r["points"], r["games_played"], r["age"]) == ("LW", "TOR", 11, 10, 24) for r in restored)
        assert restored[0]["fantasy_ppg"] == round(restored[0]["fantasy_points"] / 10, 2)
        picks = sorted([r["name"] async for r in db.trade_block.find({"item_type": "pick"})])
        assert picks == ["2027 R2 #14", "2028 R1"]
        assert await db.trade_block.count_documents({}) == 5
        assert await cleanup.run_once(db) == {"checked": 0, "backfilled": 0, "pruned": 0, "skipped": 0}
        assert cleanup._is_blank(None) and cleanup._is_blank("  ") and not cleanup._is_blank("x")
    run(scenario)


def test_the_clean_up_loop_records_each_pass():
    async def scenario(db):
        await db.trade_block.insert_one({"league_id": "l", "item_type": "pick", "pick_year": 2030, "pick_round": 3})
        task = asyncio.create_task(cleanup.trade_block_cleanup_loop(db, interval_seconds=3600))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if await db.trade_block_cleanup_runs.find_one({"_id": "latest"}):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        beat = await db.trade_block_cleanup_runs.find_one({"_id": "latest"})
        assert beat["counts"]["backfilled"] == 1 and beat["error"] is None
    run(scenario)
