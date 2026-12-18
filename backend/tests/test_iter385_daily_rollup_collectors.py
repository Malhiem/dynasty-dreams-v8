"""The daily rollup framework (upsert, prune, failure isolation) and what each built-in metric counts for a day."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from services import daily_rollup as rollup

DAY = "2026-11-10"
START = datetime(2026, 11, 10, tzinfo=timezone.utc)


@pytest.fixture()
def world():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"rollup_{uuid.uuid4().hex[:10]}"]
    try:
        yield {"db": db, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def at(hours, naive=False):
    stamp = START + timedelta(hours=hours)
    return stamp.replace(tzinfo=None) if naive else stamp.isoformat()


def test_a_rollup_mirrors_the_collector_each_day_updating_changed_rows_and_pruning_vanished_ones(world):
    db, run = world["db"], world["run"]
    output = {("league", "L1"): {"name": "One", "count": 3, "breakdown": {"a": 3}}, ("league", "L2"): {"name": "Two", "count": 1}, ("league", ""): {"name": "No id", "count": 9}}

    async def collect(_db, day):
        return dict(output)

    spec = rollup.MetricSpec("demo_metric", collect)
    assert run(rollup.rollup_metric_day(db, spec, DAY)) == {"metric": "demo_metric", "day": DAY, "upserted": 2}
    rows = {r["id"]: r for r in run(db.daily_metrics.find({"metric": "demo_metric"}).to_list(10))}
    assert set(rows) == {"L1", "L2"} and rows["L1"]["count"] == 3 and rows["L1"]["breakdown"] == {"a": 3} and rows["L2"]["breakdown"] == {}
    output.clear()
    output.update({("league", "L1"): {"name": None, "count": None}, ("team", "T1"): {"name": "Team", "count": 4}})
    run(rollup.rollup_metric_day(db, spec, DAY))
    rows = {(r["kind"], r["id"]): r for r in run(db.daily_metrics.find({"metric": "demo_metric"}).to_list(10))}
    assert set(rows) == {("league", "L1"), ("team", "T1")}, "L2 disappeared from the audit data, so its row is pruned"
    assert rows[("league", "L1")]["count"] == 0 and rows[("league", "L1")]["name"] == "?"
    output.clear()
    run(rollup.rollup_metric_day(db, spec, DAY))
    assert run(db.daily_metrics.count_documents({"metric": "demo_metric"})) == 2, "a quiet day leaves other kinds' rows alone"
    run(rollup.rollup_metric_day(db, spec, "2026-11-11"))
    assert run(db.daily_metrics.count_documents({"day": DAY})) == 2, "other days are untouched"


def test_one_failing_metric_does_not_stop_the_others_and_each_requested_day_is_rolled(world, monkeypatch):
    db, run = world["db"], world["run"]
    calls = []

    async def good(_db, day):
        calls.append(day)
        return {("league", "L1"): {"name": "One", "count": 1}}

    async def bad(_db, day):
        raise RuntimeError("boom")

    monkeypatch.setattr(rollup, "_REGISTRY", {})
    rollup.register_metric(rollup.MetricSpec("bad", bad))
    rollup.register_metric(rollup.MetricSpec("good", good, "works"))
    assert [m.key for m in rollup.registered_metrics()] == ["bad", "good"]
    report = run(rollup.run_all(db, days_back=(0, 2)))
    assert [(r["metric"], r["upserted"]) for r in report["reports"]] == [("good", 1), ("good", 1)] and len(calls) == 2 and calls[0] != calls[1]
    assert run(db.daily_metrics.count_documents({"metric": "bad"})) == 0


def test_draft_picks_are_counted_per_league_as_manual_or_auto_for_the_day(world):
    db, run = world["db"], world["run"]
    league = str(run(db.leagues.insert_one({"name": "Draft League"})).inserted_id)
    run(db.draft_picks.insert_many([
        {"league_id": league, "picked_at": at(3), "player_id": "p1"}, {"league_id": league, "picked_at": at(4), "player_id": "p2", "auto_picked": True},
        {"league_id": league, "picked_at": at(5), "player_id": None}, {"league_id": league, "picked_at": at(30), "player_id": "p3"},
        {"league_id": None, "picked_at": at(3), "player_id": "p4"}, {"league_id": "garbage-id", "picked_at": at(3), "player_id": "p5"},
    ]))
    out = run(rollup._collect_draft_picks_made(db, DAY))
    assert out[("league", league)] == {"name": "Draft League", "count": 2, "breakdown": {"auto_picked": 1, "manual": 1}}
    assert out[("league", "garbage-id")]["name"] == "(unknown league)" and len(out) == 2


def test_chat_volume_counts_user_messages_only(world):
    db, run = world["db"], world["run"]
    league = str(run(db.leagues.insert_one({"name": "Chatty"})).inserted_id)
    run(db.chat_messages.insert_many([
        {"league_id": league, "created_at": at(2, naive=True), "text": "hi"}, {"league_id": league, "created_at": at(3, naive=True), "metadata": {"trade": 1}},
        {"league_id": league, "created_at": at(4, naive=True), "is_system": True}, {"league_id": league, "created_at": at(40, naive=True)},
        {"league_id": None, "created_at": at(2, naive=True)},
    ]))
    assert run(rollup._collect_chat_messages_per_league(db, DAY)) == {("league", league): {"name": "Chatty", "count": 2, "breakdown": {"user": 2, "with_metadata": 1}}}


def test_executed_trades_are_counted_for_the_league_and_the_proposing_team(world):
    db, run = world["db"], world["run"]
    league = str(run(db.leagues.insert_one({"name": "Trading"})).inserted_id)
    team = str(run(db.teams.insert_one({"name": "Proposer FC"})).inserted_id)
    run(db.trades.insert_many([
        {"league_id": league, "status": "executed", "processed_at": at(1), "proposer_team_id": team},
        {"league_id": league, "status": "executed", "processed_at": at(2), "proposer_team_id": team, "is_multi_party": True, "proposer_team_name": "Renamed FC"},
        {"league_id": league, "status": "executed", "processed_at": at(3), "proposer_team_id": "not-an-id"},
        {"league_id": league, "status": "vetoed", "processed_at": at(3), "proposer_team_id": team},
        {"league_id": league, "status": "executed", "processed_at": at(50), "proposer_team_id": team},
        {"status": "executed", "processed_at": at(5)},
    ]))
    out = run(rollup._collect_trades_executed(db, DAY))
    assert out[("league", league)] == {"name": "Trading", "count": 3, "breakdown": {"two_party": 2, "multi_party": 1}}
    assert out[("team", team)]["name"] == "Proposer FC" and out[("team", team)]["count"] == 2, "the name comes from the first trade seen and is kept"
    assert out[("team", "not-an-id")]["name"] == "(unknown team)" and len(out) == 3


def test_waiver_claims_count_processed_claims_by_outcome_and_still_pending_ones_by_creation_day(world):
    db, run = world["db"], world["run"]
    league = str(run(db.leagues.insert_one({"name": "Waivers"})).inserted_id)
    run(db.waiver_claims.insert_many([
        {"league_id": league, "status": "won", "processed_at": at(1)}, {"league_id": league, "status": "lost", "processed_at": at(2)},
        {"league_id": league, "status": "cancelled", "processed_at": at(3)}, {"league_id": league, "processed_at": at(4)},
        {"league_id": league, "status": "pending", "processed_at": None, "created_at": at(5, naive=True)},
        {"league_id": league, "processed_at": "", "created_at": at(6, naive=True)},
        {"league_id": league, "status": "pending", "processed_at": None, "created_at": at(60, naive=True)},
        {"status": "won", "processed_at": at(1)}, {"status": "pending", "processed_at": None, "created_at": at(7, naive=True)},
    ]))
    out = run(rollup._collect_waiver_claims(db, DAY))
    assert out == {("league", league): {"name": "Waivers", "count": 6, "breakdown": {"won": 1, "lost": 1, "pending": 2, "other": 2}}}
