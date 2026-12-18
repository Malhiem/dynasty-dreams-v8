"""The two background sweepers for trades: in-draft pick trades whose review window ended, and trades nobody answered before their response deadline."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import trades


def iso(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"trade_sweeps_{uuid.uuid4().hex[:10]}"]
    sent, notices, executed = [], [], []

    async def broadcast(room, payload, *rest):
        if rest:
            payload = (payload, rest[0])
        sent.append((room, payload))

    async def notify(*args):
        notices.append(args)

    async def execute(_db, trade):
        executed.append(str(trade["_id"]))

    monkeypatch.setattr(trades, "_deps", {"db": db, "broadcast_to_room": broadcast, "create_notification": notify})
    monkeypatch.setattr(trades, "_execute_in_draft_pick_trade", execute)
    try:
        yield {"db": db, "run": loop.run_until_complete, "sent": sent, "notices": notices, "executed": executed}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def review(db, run, policy, approve=0, veto=0, expires=-60, league="L1"):
    return run(db.trades.insert_one({"league_id": league, "status": "pending_draft_review", "review_expires_at": iso(expires), "post_review_action": policy,
                                     "votes": {"approve": approve, "veto": veto}})).inserted_id


def status(db, run, trade_id):
    return run(db.trades.find_one({"_id": trade_id}))


def test_an_automatic_review_executes_unless_more_managers_vetoed_than_approved(world):
    db, run = world["db"], world["run"]
    pass_ = review(db, run, "auto_execute", approve=1, veto=1)
    blocked = review(db, run, None, approve=0, veto=2)
    waiting = review(db, run, "auto_execute", expires=600)
    assert run(trades._expire_pending_pick_trades(db)) == 2
    assert world["executed"] == [str(pass_)]
    assert status(db, run, blocked)["status"] == "vetoed" and status(db, run, blocked)["vetoed_reason"] == "auto_timer_veto_majority"
    assert status(db, run, waiting)["status"] == "pending_draft_review", "a review still inside its window is left alone"
    assert [payload["kind"] for _, payload in world["sent"]] == ["pick_trade_auto_resolved"] * 2


def test_a_majority_vote_review_needs_more_approvals_than_vetoes(world):
    db, run = world["db"], world["run"]
    approved, tied = review(db, run, "majority_vote", approve=2, veto=1), review(db, run, "majority_vote", approve=1, veto=1)
    assert run(trades._expire_pending_pick_trades(db)) == 2
    assert world["executed"] == [str(approved)]
    assert status(db, run, tied)["status"] == "expired" and status(db, run, tied)["expired_at"]


def test_the_other_review_policies_extend_the_timer_pause_the_draft_or_flag_for_an_admin(world):
    db, run = world["db"], world["run"]
    extended = review(db, run, "extend_timer", league="L2")
    paused = review(db, run, "pause_draft", league="L3")
    flagged = review(db, run, "require_admin", league="L4")
    run(db.drafts.insert_many([{"league_id": "L3", "status": "active"}, {"league_id": "L3", "status": "completed"}, {"league_id": "L2", "status": "active"}]))
    assert run(trades._expire_pending_pick_trades(db)) == 3
    again = status(db, run, extended)
    assert again["post_review_action"] == "auto_execute" and again["status"] == "pending_draft_review"
    assert 600 < (datetime.fromisoformat(again["review_expires_at"]) - datetime.now(timezone.utc)).total_seconds() <= 900, "15 more minutes"
    assert status(db, run, paused)["status"] == "expired"
    assert [d["status"] for d in run(db.drafts.find({"league_id": "L3"}).sort("status", 1).to_list(5))] == ["completed", "paused"]
    assert run(db.drafts.find_one({"league_id": "L2"}))["status"] == "active", "other leagues' drafts are untouched"
    assert status(db, run, flagged)["flagged_for_admin"] is True and status(db, run, flagged)["status"] == "pending_draft_review"
    assert world["executed"] == []


def test_a_failed_chat_broadcast_does_not_stop_the_review_sweeper(world, monkeypatch):
    db, run = world["db"], world["run"]

    async def broken(*args, **kwargs):
        raise RuntimeError("socket gone")

    monkeypatch.setitem(trades._deps, "broadcast_to_room", broken)
    review(db, run, "auto_execute")
    assert run(trades._expire_pending_pick_trades(db)) == 1 and len(world["executed"]) == 1


def test_trades_nobody_answered_in_time_expire_and_tell_the_sender(world):
    db, run = world["db"], world["run"]
    late = run(db.trades.insert_one({"league_id": "L1", "status": "proposed", "response_expires_at": iso(-30), "response_deadline": "1d", "proposer_id": "sender-1"})).inserted_id
    late_pending = run(db.trades.insert_one({"league_id": "L1", "status": "pending_acceptance", "response_expires_at": iso(-30), "created_by": "creator-1"})).inserted_id
    nameless = run(db.trades.insert_one({"league_id": "L1", "status": "proposed", "response_expires_at": iso(-30)})).inserted_id
    in_time = run(db.trades.insert_one({"league_id": "L1", "status": "proposed", "response_expires_at": iso(3600)})).inserted_id
    indefinite = run(db.trades.insert_one({"league_id": "L1", "status": "proposed", "response_expires_at": None})).inserted_id
    answered = run(db.trades.insert_one({"league_id": "L1", "status": "accepted", "response_expires_at": iso(-30)})).inserted_id
    assert run(trades._expire_unanswered_trades(db)) == 3
    for trade_id in (late, late_pending, nameless):
        assert status(db, run, trade_id)["status"] == "expired" and status(db, run, trade_id)["expired_reason"] == "response_deadline"
    assert [status(db, run, t)["status"] for t in (in_time, indefinite, answered)] == ["proposed", "proposed", "accepted"]
    assert sorted((n[0], n[2]) for n in world["notices"]) == [("creator-1", "Trade expired"), ("sender-1", "Trade expired")], "a trade with no known sender is expired quietly"
    assert next(n for n in world["notices"] if n[0] == "sender-1")[3].startswith("Your trade was not answered within")
    assert all(room == "league_L1" and event == "trade_expired" for room, (event, _) in [(r, p) for r, p in world["sent"]]) and len(world["sent"]) == 3
    assert run(trades._expire_unanswered_trades(db)) == 0, "a second sweep finds nothing left to expire"
