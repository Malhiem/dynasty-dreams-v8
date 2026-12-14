"""What the API does when its process starts and stops.

Start-up runs on every deploy and restart, not when a user opens the app. It creates indexes, repairs old data,
seeds the admin account once and starts the background workers. These tests run it in-process against a scratch
database inside the disposable test Mongo, with every worker loop replaced by a recorder so nothing reaches the NHL
API. The hand-written sweepers that live inside start-up run for one pass each against that scratch database.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

import server

ADMIN_EMAIL = "startup-admin@example.test"
ADMIN_PASSWORD = "Startup-Test-Pass-1"
CREDENTIALS_FILE = Path("/app/memory/test_credentials.md")

# module path, loop function: every long-running worker the API starts.
WORKER_LOOPS = [
    ("routes.platform_ops", "alerts_sweeper_loop"),
    ("services.notification_worker", "notification_worker_loop"),
    ("services.draft_autostart_worker", "draft_autostart_loop"),
    ("services.draft_pick_timer_worker", "draft_pick_timer_loop"),
    ("services.commissioner_activity_rollup", "commissioner_activity_rollup_loop"),
    ("services.daily_rollup", "daily_rollup_loop"),
    ("services.trade_block_cleanup_worker", "trade_block_cleanup_loop"),
    ("services.manager_skill", "manager_skill_loop"),
    ("services.nhl_roster_sync_worker", "nhl_roster_sync_loop"),
    ("services.injury_news_scraper", "injury_news_loop"),
    ("services.player_trends_aggregator", "player_trends_loop"),
    ("live_scoring_worker", "live_scoring_loop"),
    ("ownership_snapshot_worker", "ownership_snapshot_loop"),
    ("playoff_tbd_worker", "tbd_deadline_loop"),
    ("services.season_totals", "season_totals_loop"),
    ("services.game_catchup", "game_catchup_loop"),
    ("player_data_backfill_worker", "player_data_backfill_loop"),
]
ALWAYS_STARTED = {name for _, name in WORKER_LOOPS} - {"season_totals_loop", "game_catchup_loop", "player_data_backfill_loop"}
NHL_BOUND = {"season_totals_loop", "game_catchup_loop", "player_data_backfill_loop"}
INLINE_SWEEPERS = {"_pick_trade_sweeper", "_pending_trade_processor", "_empty_league_sweeper",
                   "_waivers_scheduler_loop", "_archived_drafts_sweeper", "_draft_class_monthly_sync"}


class _StopLoop(BaseException):
    """Raised in place of a sweeper's sleep so a loop runs exactly one pass."""


async def _one_pass(coro):
    real_sleep = asyncio.sleep

    async def stop(*_args, **_kwargs):
        raise _StopLoop()

    asyncio.sleep = stop
    try:
        await coro
    except _StopLoop:
        pass
    finally:
        asyncio.sleep = real_sleep


class Boot:
    """The result of one start-up: scratch database, workers started and the sweepers it defined."""

    def __init__(self, db, started, inline, returned_early):
        self.db, self.started, self.inline, self.returned_early = db, started, inline, returned_early

    async def pass_of(self, name):
        await _one_pass(self.inline.pop(name))


def _boot(monkeypatch, *, seed=None, env=None, after=None, nhl_workers=False, broken=()):
    """Run server.startup() once on a scratch database. `seed(db)` runs first, `after(boot)` runs before cleanup."""
    env = {"ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD, "E2E_MODE": "false", **(env or {})}
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    if nhl_workers:
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    started = []

    def fake_loop(name):
        if name in broken:
            def cannot_start(*_args, **_kwargs):
                raise RuntimeError("cannot start")
            return cannot_start

        async def loop(*_args, **_kwargs):
            started.append(name)
        loop.__name__ = loop.__qualname__ = name
        return loop

    for module, name in WORKER_LOOPS:
        monkeypatch.setattr(f"{module}.{name}", fake_loop(name))

    async def run():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        scratch = client[f"startup_test_{uuid.uuid4().hex[:10]}"]
        monkeypatch.setattr(server, "db", scratch)
        inline = {}
        real_create_task = asyncio.create_task

        def create_task(coro, **kwargs):
            if coro.__name__.startswith("_"):      # a sweeper defined inside start-up: the test runs it by hand
                inline[coro.__name__] = coro
                return None
            return real_create_task(coro, **kwargs)

        monkeypatch.setattr(asyncio, "create_task", create_task)
        try:
            if seed:
                await seed(scratch)
            await server.startup()
            for _ in range(3):
                await asyncio.sleep(0)             # let the recorder loops that were scheduled as tasks run
            returned_early = not inline
            boot = Boot(scratch, started, inline, returned_early)
            if after:
                await after(boot)
            for leftover in boot.inline.values():
                leftover.close()
        finally:
            monkeypatch.setattr(asyncio, "create_task", real_create_task)
            await client.drop_database(scratch.name)
            client.close()

    credentials_before = CREDENTIALS_FILE.stat().st_mtime if CREDENTIALS_FILE.exists() else None
    asyncio.run(run())
    credentials_after = CREDENTIALS_FILE.stat().st_mtime if CREDENTIALS_FILE.exists() else None
    assert credentials_after == credentials_before, "start-up must not write the admin password to disk"
    return started


# ---------------------------------------------------------------- admin account and indexes

def test_first_boot_creates_the_admin_account_and_the_unique_email_index(monkeypatch):
    seen = {}

    async def after(boot):
        admin = await boot.db.users.find_one({"email": ADMIN_EMAIL})
        seen["admin"] = admin
        seen["email_index_unique"] = (await boot.db.users.index_information())["email_1"].get("unique")

    _boot(monkeypatch, after=after)
    admin = seen["admin"]
    assert admin["role"] == "admin" and admin["name"] == "Admin"
    assert server.verify_password(ADMIN_PASSWORD, admin["password_hash"])
    assert "password" not in admin, "only the hash is stored"
    assert seen["email_index_unique"] is True


@pytest.mark.parametrize("password", [None, "", "admin123"])
def test_no_usable_admin_password_means_no_admin_account_but_the_server_still_boots(monkeypatch, password):
    seen = {}

    async def after(boot):
        seen["users"] = await boot.db.users.count_documents({})

    started = _boot(monkeypatch, env={"ADMIN_PASSWORD": password}, after=after)
    assert seen["users"] == 0
    assert ALWAYS_STARTED <= set(started), "workers still start without an admin seed"


def test_a_normal_boot_never_overwrites_an_existing_admin_password(monkeypatch):
    original = server.hash_password("the-password-changed-in-the-app")
    seen = {}

    async def seed(db):
        await db.users.insert_one({"email": ADMIN_EMAIL, "password_hash": original, "role": "admin", "name": "Admin"})

    async def after(boot):
        seen["hash"] = (await boot.db.users.find_one({"email": ADMIN_EMAIL}))["password_hash"]

    _boot(monkeypatch, seed=seed, after=after)
    assert seen["hash"] == original


def test_the_admin_account_is_not_recreated_once_another_senior_admin_exists(monkeypatch):
    seen = {}

    async def seed(db):
        await db.users.insert_one({"email": "someone@example.test", "password_hash": "x", "role": "admin",
                                   "admin_tier": "senior_admin", "name": "Someone"})

    async def after(boot):
        seen["admin"] = await boot.db.users.find_one({"email": ADMIN_EMAIL})

    _boot(monkeypatch, seed=seed, after=after)
    assert seen["admin"] is None


def test_the_e2e_stack_resets_the_admin_password_and_starts_no_workers(monkeypatch):
    seen = {}

    async def seed(db):
        await db.users.insert_one({"email": ADMIN_EMAIL, "password_hash": server.hash_password("stale"), "role": "admin"})

    async def after(boot):
        seen["hash"] = (await boot.db.users.find_one({"email": ADMIN_EMAIL}))["password_hash"]
        seen["inline"] = set(boot.inline)

    started = _boot(monkeypatch, seed=seed, env={"E2E_MODE": "true"}, after=after)
    assert server.verify_password(ADMIN_PASSWORD, seen["hash"])
    assert started == [] and seen["inline"] == set(), "E2E mode disables every background worker"


def test_the_e2e_stack_keeps_an_admin_password_that_already_matches(monkeypatch):
    seen = {}
    current = server.hash_password(ADMIN_PASSWORD)

    async def seed(db):
        await db.users.insert_one({"email": ADMIN_EMAIL, "password_hash": current, "role": "admin"})

    async def after(boot):
        seen["hash"] = (await boot.db.users.find_one({"email": ADMIN_EMAIL}))["password_hash"]

    _boot(monkeypatch, seed=seed, env={"E2E_MODE": "true"}, after=after)
    assert seen["hash"] == current, "a matching password is not rehashed"


# ---------------------------------------------------------------- repairs that run on every boot

def test_old_playoff_games_are_taken_out_of_the_season_record_once(monkeypatch):
    ids = {}
    seen = {}

    async def seed(db):
        league = (await db.leagues.insert_one({"name": "Old league"})).inserted_id
        lid = str(league)
        home = (await db.teams.insert_one({"league_id": lid, "name": "Home", "wins": 5, "losses": 0, "ties": 0,
                                           "points_for": 500.0, "points_against": 300.0})).inserted_id
        away = (await db.teams.insert_one({"league_id": lid, "name": "Away", "wins": 2, "losses": 4, "ties": 0,
                                           "points_for": 300.0, "points_against": 500.0})).inserted_id
        await db.matchups.insert_one({"league_id": lid, "home_team_id": str(home), "away_team_id": str(away), "status": "final",
                                      "is_playoff": True, "home_score": 100.0, "away_score": 80.0, "winner": str(home)})
        ids.update(home=home, away=away)

    async def after(boot):
        seen["first"] = {k: await boot.db.teams.find_one({"_id": v}) for k, v in (("home", ids["home"]), ("away", ids["away"]))}
        seen["matchup_flagged"] = (await boot.db.matchups.find_one({}))["record_separated"]

    _boot(monkeypatch, seed=seed, after=after)
    home, away = seen["first"]["home"], seen["first"]["away"]
    assert (home["wins"], home["points_for"]) == (4, 400.0), "the playoff win leaves the regular-season record"
    assert (away["losses"], away["points_against"]) == (3, 400.0)
    assert home["playoff_wins"] == 1 and away["playoff_losses"] == 1
    assert seen["matchup_flagged"] is True


def test_a_failing_repair_does_not_stop_the_server_from_starting(monkeypatch):
    async def explode(*_args, **_kwargs):
        raise RuntimeError("repair failed")

    monkeypatch.setattr("services.season_record.separate_playoff_results", explode)

    async def seed(db):
        await db.leagues.insert_one({"name": "Any league"})

    started = _boot(monkeypatch, seed=seed)
    assert ALWAYS_STARTED <= set(started)


# ---------------------------------------------------------------- which workers start

def test_every_background_worker_and_sweeper_is_started_on_a_normal_boot(monkeypatch):
    seen = {}

    async def after(boot):
        seen["inline"] = set(boot.inline)

    started = _boot(monkeypatch, after=after)
    assert set(started) == ALWAYS_STARTED
    assert seen["inline"] == INLINE_SWEEPERS


def test_tests_never_start_the_workers_that_call_the_public_nhl_api(monkeypatch):
    started = _boot(monkeypatch)
    assert NHL_BOUND.isdisjoint(started)


def test_the_nhl_bound_workers_start_outside_tests_and_each_has_an_off_switch(monkeypatch):
    assert NHL_BOUND <= set(_boot(monkeypatch, nhl_workers=True))
    without_totals = set(_boot(monkeypatch, nhl_workers=True, env={"SEASON_TOTALS_ENABLED": "false"}))
    assert "season_totals_loop" not in without_totals and "game_catchup_loop" in without_totals
    without_catchup = set(_boot(monkeypatch, nhl_workers=True, env={"SEASON_TOTALS_ENABLED": None, "GAME_CATCHUP_ENABLED": "false"}))
    assert "game_catchup_loop" not in without_catchup and "season_totals_loop" in without_catchup


def test_one_worker_failing_to_start_does_not_stop_the_others(monkeypatch):
    started = _boot(monkeypatch, broken=("notification_worker_loop", "manager_skill_loop", "live_scoring_loop", "tbd_deadline_loop"))
    assert not {"notification_worker_loop", "manager_skill_loop", "live_scoring_loop", "tbd_deadline_loop"} & set(started)
    assert {"draft_autostart_loop", "injury_news_loop", "ownership_snapshot_loop", "player_trends_loop"} <= set(started)


# ---------------------------------------------------------------- the sweepers defined inside start-up

def _iso(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


def test_the_pending_trade_processor_executes_due_trades_and_survives_a_failing_one(monkeypatch):
    executed = []
    seen = {}

    async def fake_execute(trade):
        if trade["tag"] == "boom":
            raise RuntimeError("engine error")
        executed.append(trade["tag"])
        return {"executed": trade["tag"] != "deferred"}

    monkeypatch.setattr(server, "_execute_trade", fake_execute)

    async def seed(db):
        await db.trades.insert_many([
            {"tag": "due", "status": "pending", "processes_at": _iso(minutes=-5)},
            {"tag": "boom", "status": "pending", "processes_at": _iso(minutes=-5)},
            {"tag": "deferred", "status": "pending", "processes_at": _iso(minutes=-5)},
            {"tag": "later", "status": "pending", "processes_at": _iso(hours=3)},
            {"tag": "no-time", "status": "pending", "processes_at": None},
            {"tag": "done", "status": "executed", "processes_at": _iso(minutes=-5)},
        ])

    async def after(boot):
        await boot.pass_of("_pending_trade_processor")
        seen["status"] = {t["tag"]: t["status"] async for t in boot.db.trades.find({})}
        seen["processed_at"] = (await boot.db.trades.find_one({"tag": "due"})).get("processed_at")

    _boot(monkeypatch, seed=seed, after=after)
    assert sorted(executed) == ["deferred", "due"], "only due, pending trades are run; one failure doesn't stop the rest"
    assert seen["status"] == {"due": "executed", "boom": "pending", "deferred": "pending",
                              "later": "pending", "no-time": "pending", "done": "executed"}
    assert seen["processed_at"]


def test_the_pick_trade_sweeper_expires_unanswered_trades(monkeypatch):
    seen = {}

    async def seed(db):
        await db.trades.insert_many([
            {"tag": "overdue", "status": "proposed", "response_expires_at": _iso(minutes=-1), "league_id": "L1"},
            {"tag": "open", "status": "proposed", "response_expires_at": _iso(hours=2), "league_id": "L1"},
            {"tag": "indefinite", "status": "pending_acceptance", "league_id": "L1"},
        ])

    async def after(boot):
        await boot.pass_of("_pick_trade_sweeper")
        seen["status"] = {t["tag"]: t["status"] async for t in boot.db.trades.find({})}

    _boot(monkeypatch, seed=seed, after=after)
    assert seen["status"] == {"overdue": "expired", "open": "proposed", "indefinite": "pending_acceptance"}


def test_the_empty_league_sweeper_marks_then_deletes_leagues_with_no_teams(monkeypatch):
    seen = {}
    ids = {}

    async def seed(db):
        ids["fresh"] = (await db.leagues.insert_one({"name": "fresh-empty"})).inserted_id
        ids["stale"] = (await db.leagues.insert_one({"name": "stale-empty", "empty_since": _iso(days=-3)})).inserted_id
        ids["recent"] = (await db.leagues.insert_one({"name": "recent-empty", "empty_since": _iso(days=-1)})).inserted_id
        ids["revived"] = (await db.leagues.insert_one({"name": "has-team", "empty_since": _iso(days=-5)})).inserted_id
        ids["garbled"] = (await db.leagues.insert_one({"name": "garbled", "empty_since": "not a date"})).inserted_id
        await db.teams.insert_one({"league_id": str(ids["revived"]), "name": "T"})
        stale = str(ids["stale"])
        for collection in ("league_invites", "forum_threads", "forum_posts", "roster_snapshots"):
            await db[collection].insert_one({"league_id": stale})

    async def after(boot):
        await boot.pass_of("_empty_league_sweeper")
        db = boot.db
        seen["leagues"] = {l["name"]: l async for l in db.leagues.find({})}
        seen["leftovers"] = sum([await db[c].count_documents({"league_id": str(ids["stale"])})
                                 for c in ("league_invites", "forum_threads", "forum_posts", "roster_snapshots")])

    _boot(monkeypatch, seed=seed, after=after)
    leagues = seen["leagues"]
    assert set(leagues) == {"fresh-empty", "recent-empty", "has-team", "garbled"}, "empty for 2+ days: deleted"
    assert leagues["fresh-empty"].get("empty_since"), "first sighting is only marked"
    assert leagues["recent-empty"]["empty_since"] and "empty_since" not in leagues["has-team"], "a league with a team is cleared"
    assert leagues["garbled"]["empty_since"] == "not a date", "an unreadable mark is treated as new, not as old"
    assert seen["leftovers"] == 0, "the deleted league's invites, forum and snapshots go with it"


def test_the_waivers_scheduler_processes_only_waiver_leagues_and_survives_one_failing(monkeypatch):
    processed = []
    ids = {}

    async def fake_process(db, league_id, log_activity=None, broadcast=None):
        processed.append(league_id)
        assert callable(log_activity) and callable(broadcast)
        if league_id == str(ids["bad"]):
            raise RuntimeError("one league fails")

    monkeypatch.setattr("services.waiver_engine.process_pending_claims", fake_process)

    async def seed(db):
        ids["bad"] = (await db.leagues.insert_one({"transactions_config": {"waiver": {"enabled": True}}})).inserted_id
        ids["good"] = (await db.leagues.insert_one({"transactions_config": {"waiver": {"enabled": True}}})).inserted_id
        await db.leagues.insert_one({"transactions_config": {"waiver": {"enabled": False}}})
        await db.leagues.insert_one({"name": "no config"})

    async def after(boot):
        await boot.pass_of("_waivers_scheduler_loop")

    _boot(monkeypatch, seed=seed, after=after)
    assert sorted(processed) == sorted([str(ids["bad"]), str(ids["good"])])


def test_the_archived_drafts_sweeper_purges_after_15_days_and_leaves_an_audit_row(monkeypatch):
    seen = {}

    async def seed(db):
        league = (await db.leagues.insert_one({"name": "L", "commissioner_id": "commish-1"})).inserted_id
        await db.drafts.insert_many([
            {"name": "old", "status": "archived", "archived_at": _iso(days=-16), "league_id": str(league), "total_rounds": 5},
            {"name": "orphan", "status": "archived", "archived_at": _iso(days=-20), "league_id": "not-an-object-id"},
            {"name": "recent", "status": "archived", "archived_at": _iso(days=-3), "league_id": str(league)},
            {"name": "live", "status": "in_progress", "archived_at": _iso(days=-30), "league_id": str(league)},
        ])

    async def after(boot):
        await boot.pass_of("_archived_drafts_sweeper")
        seen["drafts"] = sorted([d["name"] async for d in boot.db.drafts.find({})])
        seen["audits"] = {a["metadata"]["draft_name"]: a async for a in boot.db.admin_user_actions.find({"action": "draft_auto_purge"})}

    _boot(monkeypatch, seed=seed, after=after)
    assert seen["drafts"] == ["live", "recent"]
    assert set(seen["audits"]) == {"old", "orphan"}
    old = seen["audits"]["old"]
    assert old["admin_id"] == "__system__" and old["target_user_id"] == "commish-1" and old["mocked"] is False
    assert seen["audits"]["orphan"]["target_user_id"] is None


def test_the_monthly_draft_class_sync_does_nothing_outside_the_15th(monkeypatch):
    from freezegun import freeze_time

    seen = {}

    def no_network(*_args, **_kwargs):
        raise AssertionError("the sync must not call the NHL API on any day but the 15th")

    monkeypatch.setattr("httpx.AsyncClient", no_network)

    async def after(boot):
        with freeze_time("2026-12-14 12:00:00"):
            await boot.pass_of("_draft_class_monthly_sync")
        seen["players"] = await boot.db.players.count_documents({})

    _boot(monkeypatch, after=after)
    assert seen["players"] == 0


def test_a_sweeper_pass_that_hits_a_database_error_logs_it_and_keeps_looping(monkeypatch):
    """Each loop ends a pass by sleeping; reaching that sleep (our stop signal) proves the error did not kill the loop."""
    class Exploding:
        def __getattr__(self, _name):
            raise RuntimeError("database unavailable")

    async def failing_pending_pick_trades(_db):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("routes.trades._expire_pending_pick_trades", failing_pending_pick_trades)
    survived = []

    async def after(boot):
        monkeypatch.setattr(server, "db", Exploding())
        for name in sorted(INLINE_SWEEPERS - {"_draft_class_monthly_sync"}):
            await boot.pass_of(name)      # a loop that died would raise RuntimeError here instead of reaching its sleep
            survived.append(name)

    _boot(monkeypatch, after=after)
    assert set(survived) == INLINE_SWEEPERS - {"_draft_class_monthly_sync"}


# ---------------------------------------------------------------- shutdown

def test_shutdown_cancels_every_worker_task_and_closes_the_database_client(monkeypatch):
    closed = []

    class FakeClient:
        def close(self):
            closed.append(True)

    monkeypatch.setattr(server, "client", FakeClient())
    names = ("live_scoring_task", "ownership_snapshot_task", "season_totals_task", "game_catchup_task",
             "tbd_deadline_task", "player_data_backfill_task")

    async def run():
        tasks = {name: asyncio.get_running_loop().create_task(asyncio.sleep(3600)) for name in names}
        for name, task in tasks.items():
            setattr(server.fastapi_app.state, name, task)
        try:
            await server.shutdown()
            await asyncio.sleep(0)
            return {name: task.cancelled() for name, task in tasks.items()}
        finally:
            for name in names:
                delattr(server.fastapi_app.state, name)

    assert asyncio.run(run()) == {name: True for name in names}
    assert closed == [True]


def test_shutdown_works_when_no_worker_was_started(monkeypatch):
    closed = []

    class FakeClient:
        def close(self):
            closed.append(True)

    monkeypatch.setattr(server, "client", FakeClient())
    asyncio.run(server.shutdown())
    assert closed == [True]
