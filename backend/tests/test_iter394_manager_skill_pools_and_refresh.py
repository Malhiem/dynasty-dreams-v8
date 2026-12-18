"""Manager skill: which teams make up the comparison pool, how a nightly refresh survives a bad league or team, and the worker loop."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from services import manager_skill as ms


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"skill_{uuid.uuid4().hex[:10]}"]
    monkeypatch.setitem(ms._pools, "at", None)
    try:
        yield {"db": db, "run": loop.run_until_complete}
    finally:
        ms._pools.update({"at": None, "lineup": [], "waiver": [], "draft": [], "trade": []})
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def skill(team, qualifying=True, days=10, eff=0.9, adds=3, waiver=5.0, picks=5, draft=2.0, trades=3, trade=1.0):
    return {"_id": team, "qualifying": qualifying, "lineup": {"efficiency": eff, "days_scored": days}, "waiver": {"adds": adds, "value": waiver},
            "draft": {"picks": picks, "value": draft}, "trade": {"trades": trades, "value": trade}}


def test_the_pool_only_holds_qualifying_teams_with_enough_games_adds_picks_and_trades_sorted_for_ranking(world):
    db, run = world["db"], world["run"]
    run(db.manager_skill.insert_many([
        skill("a", eff=0.7, waiver=3.0, draft=1.0, trade=-1.0), skill("b", eff=0.9, waiver=8.0, draft=4.0, trade=2.0),
        skill("c", qualifying=False, eff=0.99),
        skill("thin", days=9, adds=2, picks=4, trades=2, eff=0.1, waiver=-9.0, draft=-9.0, trade=-9.0),
        {"_id": "empty", "qualifying": True},
    ]))
    pools = run(ms.load_pools(db))
    assert pools["lineup"] == [0.7, 0.9] and pools["waiver"] == [3.0, 8.0] and pools["draft"] == [1.0, 4.0] and pools["trade"] == [-1.0, 2.0]
    run(db.manager_skill.insert_one(skill("late", eff=0.5)))
    assert run(ms.load_pools(db))["lineup"] == [0.7, 0.9], "the pool is cached for a minute"
    ms._pools["at"] = datetime.now(timezone.utc) - timedelta(seconds=61)
    assert run(ms.load_pools(db))["lineup"] == [0.5, 0.7, 0.9]


def test_a_nightly_refresh_skips_opted_out_leagues_and_keeps_going_after_a_failing_league_or_team(world, monkeypatch):
    db, run = world["db"], world["run"]
    good = str(run(db.leagues.insert_one({"name": "Good"})).inserted_id)
    broken = str(run(db.leagues.insert_one({"name": "Broken context"})).inserted_id)
    run(db.leagues.insert_many([{"name": "Opted out", "elo_enabled": False}, {"name": "Sandbox", "is_test_sandbox": True}]))
    for league, names in ((good, ["fine", "explodes", "fine too"]), (broken, ["never reached"])):
        run(db.teams.insert_many([{"league_id": league, "name": n} for n in names]))
    computed = []

    async def fake_context(_db, league):
        if league["name"] == "Broken context":
            raise RuntimeError("no context")
        return {"ctx": league["name"]}

    async def fake_compute(_db, league, team, ctx):
        if team["name"] == "explodes":
            raise RuntimeError("bad team")
        computed.append((team["name"], ctx))

    monkeypatch.setattr(ms, "league_context", fake_context)
    monkeypatch.setattr(ms, "compute_team", fake_compute)
    ms._pools["at"] = datetime.now(timezone.utc)
    assert run(ms.refresh_all(db)) == {"teams": 2, "errors": 2}
    assert sorted(name for name, _ in computed) == ["fine", "fine too"] and all(ctx == {"ctx": "Good"} for _, ctx in computed)
    assert ms._pools["at"] is None, "the cached pool is dropped so the next read sees the new numbers"


def test_the_worker_loop_refreshes_when_it_holds_the_lease_and_survives_errors(world, monkeypatch):
    from contextlib import asynccontextmanager
    from services import worker_lease
    db, run = world["db"], world["run"]
    calls = {"refresh": 0, "lease": 0}
    outcomes = iter([True, False, "error"])

    @asynccontextmanager
    async def fake_lease(_db, name, **kw):
        calls["lease"] += 1
        outcome = next(outcomes)
        if outcome == "error":
            raise RuntimeError("lease store down")
        yield outcome

    async def fake_refresh(_db):
        calls["refresh"] += 1
        return {"teams": 1, "errors": 0}

    async def fake_sleep(_seconds):
        if calls["lease"] >= 3:
            raise asyncio.CancelledError()

    monkeypatch.setattr(worker_lease, "held", fake_lease)
    monkeypatch.setattr(ms, "refresh_all", fake_refresh)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        run(ms.manager_skill_loop(db, interval_seconds=60))
    assert calls == {"refresh": 1, "lease": 3}, "only the pass that got the lease did the work"
