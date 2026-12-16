"""The platform's critical alerts (stalled NHL sync, backend error spike, dead-league surge), how an admin silences one, the sweeper that broadcasts changes, and the log tail they read."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import platform_ops


@pytest.fixture()
def world(monkeypatch, tmp_path):
    """A scratch database wired into the module, with its log folder pointed at an empty temp folder."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"alerts_{uuid.uuid4().hex[:10]}"]
    broadcasts = []

    async def broadcast(room, event, payload):
        broadcasts.append((room, event, payload))

    monkeypatch.setattr(platform_ops, "_deps", {"db": db, "broadcast_to_room": broadcast})
    monkeypatch.setattr(platform_ops, "_LOG_DIR", tmp_path)
    monkeypatch.setattr(platform_ops, "_last_alert_ids", set())
    try:
        yield {"db": db, "logs": tmp_path, "broadcasts": broadcasts, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def ids(alerts):
    return sorted(a["id"] for a in alerts)


def test_a_platform_that_never_synced_raises_no_sync_alert_but_one_that_stalled_does(world):
    db, run = world["db"], world["run"]
    assert run(platform_ops.compute_active_alerts()) == []
    run(db.players.insert_one({"name": "Never Synced"}))
    assert run(platform_ops.compute_active_alerts()) == [], "no sync history at all is not reported as degraded"
    stale = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    run(db.players.insert_one({"name": "Stale", "last_synced_at": stale}))
    alerts = run(platform_ops.compute_active_alerts())
    assert ids(alerts) == ["sync_degraded"] and alerts[0]["severity"] == "critical" and stale in alerts[0]["detail"]
    run(db.players.insert_one({"name": "Fresh", "last_synced_at": datetime.now(timezone.utc).isoformat()}))
    assert run(platform_ops.compute_active_alerts()) == []


def test_more_than_fifty_error_lines_in_the_last_hundred_raise_an_error_rate_alert(world):
    logs, run = world["logs"], world["run"]
    assert platform_ops._tail_log_file("backend") == {"service": "backend", "lines": [], "error_count": 0, "tail_size": 0, "log_file": None}
    (logs / "backend.err.log").write_text("\n".join(["Traceback (most recent call last):"] * 50 + ["all good"] * 50))
    assert run(platform_ops.compute_active_alerts()) == [], "exactly fifty errors is not yet a spike"
    (logs / "backend.err.log").write_text("\n".join(["ERROR something broke"] * 51 + ["fine"] * 49))
    alerts = run(platform_ops.compute_active_alerts())
    assert ids(alerts) == ["high_error_rate"] and "51 errors in last 100 log lines" in alerts[0]["detail"]
    (logs / "backend.out.log").write_text("newer output line\n")
    os.utime(logs / "backend.err.log", (1, 1))
    tail = platform_ops._tail_log_file("backend", lines=5)
    assert tail["log_file"] == "backend.out.log" and tail["lines"] == [{"is_error": False, "line": "newer output line"}], "the most recently written log file wins"


def test_a_log_file_that_cannot_be_read_is_reported_empty(world):
    unreadable = world["logs"] / "backend.err.log"
    unreadable.mkdir()
    os.utime(unreadable, None)
    assert platform_ops._tail_log_file("backend") == {"service": "backend", "lines": [], "error_count": 0, "tail_size": 0, "log_file": "backend.err.log"}


def test_three_or_more_active_leagues_with_no_recent_matchups_raise_a_dead_league_warning(world):
    db, run = world["db"], world["run"]
    old = datetime.now(timezone.utc) - timedelta(days=45)
    leagues = [run(db.leagues.insert_one({"name": f"Dead {i}", "status": "active"})).inserted_id for i in range(3)]
    run(db.leagues.insert_one({"name": "Archived", "status": "archived"}))
    live = run(db.leagues.insert_one({"name": "Busy", "status": "active"})).inserted_id
    run(db.matchups.insert_one({"league_id": str(live), "created_at": datetime.now(timezone.utc).isoformat()}))
    run(db.matchups.insert_one({"league_id": str(leagues[0]), "created_at": old}))
    run(db.matchups.insert_one({"league_id": str(leagues[1]), "created_at": old.isoformat()}))
    assert run(platform_ops.compute_active_alerts()) == [], "leagues that never had a matchup are not counted, so two dead leagues so far"
    run(db.matchups.insert_one({"league_id": str(leagues[2]), "created_at": old.isoformat()}))
    alerts = run(platform_ops.compute_active_alerts())
    assert ids(alerts) == ["dead_league_surge"] and alerts[0]["severity"] == "warning" and "3 active leagues" in alerts[0]["detail"]


def test_an_acknowledged_alert_is_silenced_until_its_window_ends(world):
    db, run = world["db"], world["run"]
    now = datetime.now(timezone.utc)
    run(db.alert_acknowledgements.insert_many([
        {"alert_id": "sync_degraded", "expires_at": (now + timedelta(minutes=30)).isoformat()},
        {"alert_id": "high_error_rate", "expires_at": (now - timedelta(minutes=30)).isoformat()},
        {"expires_at": (now + timedelta(minutes=30)).isoformat()},
    ]))
    assert run(platform_ops._active_ack_ids()) == {"sync_degraded"}


def test_the_sweeper_broadcasts_to_platform_admins_only_when_the_set_of_alerts_changes(world, monkeypatch):
    db, run, broadcasts = world["db"], world["run"], world["broadcasts"]
    run(db.players.insert_one({"name": "Stale", "last_synced_at": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()}))
    ticks = {"n": 0}

    async def fake_sleep(seconds):
        assert seconds == 60
        ticks["n"] += 1
        if ticks["n"] == 2:
            run_ack = db.alert_acknowledgements.insert_one({"alert_id": "sync_degraded", "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()})
            await run_ack
        if ticks["n"] >= 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        run(platform_ops.alerts_sweeper_loop())
    assert [(room, event, ids(payload["alerts"])) for room, event, payload in broadcasts] == [("platform_admins", "critical_alerts", ["sync_degraded"]), ("platform_admins", "critical_alerts", [])], \
        "one broadcast when the alert appears (not repeated while unchanged) and one when an admin silences it"


def test_the_sweeper_does_nothing_without_a_broadcast_channel_and_survives_a_failing_check(world, monkeypatch):
    run = world["run"]
    monkeypatch.setattr(platform_ops, "_deps", {"db": world["db"]})
    run(platform_ops.alerts_sweeper_loop())

    async def explode():
        raise RuntimeError("database away")

    async def stop(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(platform_ops, "_deps", {"db": world["db"], "broadcast_to_room": lambda *a: None})
    monkeypatch.setattr(platform_ops, "compute_active_alerts", explode)
    monkeypatch.setattr(asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        run(platform_ops.alerts_sweeper_loop())
