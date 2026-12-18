"""Proposing a trade: a platform lock between two managers stops it, a normal proposal reaches the recipient, who alone may snooze it."""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from routes.trades import _schedule_processing


def call(user, method, path, **kwargs):
    return requests.request(method, f"{API_URL}/api{path}", headers=user["headers"], timeout=30, **kwargs)


@pytest.fixture
def pair(private_team, security_users, security_db):
    """The league's fixture owner and a second manager, each with one player on their roster."""
    league, owner, manager = private_team["league_id"], private_team["owner"], security_users()
    tag = uuid.uuid4().hex[:8]
    security_db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(private_team["id"])}})
    mine_player = security_db.players.insert_one({"name": f"Mine {tag}", "position": "C", "team": "AAA", "points": 10}).inserted_id
    theirs_player = security_db.players.insert_one({"name": f"Theirs {tag}", "position": "D", "team": "BBB", "points": 5}).inserted_id
    security_db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"roster": [str(mine_player)]}})
    theirs = security_db.teams.insert_one({"league_id": league, "name": f"Theirs {tag}", "owner_id": manager["id"], "owner_name": manager["username"], "roster": [str(theirs_player)]}).inserted_id
    try:
        yield {"league": league, "owner": owner, "manager": manager, "mine": str(mine_player), "theirs_player": str(theirs_player), "theirs": str(theirs)}
    finally:
        security_db.trades.delete_many({"league_id": league})
        security_db.trade_locks.delete_many({"user_ids": owner["id"]})
        security_db.players.delete_many({"name": {"$regex": f" {tag}$"}})
        security_db.teams.delete_one({"_id": theirs})


def proposal(p, **extra):
    return {"league_id": p["league"], "target_team_id": p["theirs"],
            "assets_offered": [{"asset_type": "player", "player_id": p["mine"]}],
            "assets_requested": [{"asset_type": "player", "player_id": p["theirs_player"]}], **extra}


def test_a_platform_lock_between_two_managers_stops_the_proposal_until_it_is_lifted(pair, security_db):
    owner = pair["owner"]
    lock = security_db.trade_locks.insert_one({"active": True, "user_ids": [owner["id"], pair["manager"]["id"]], "league_id": None, "reason": "collusion review"}).inserted_id
    refused = call(owner, "POST", "/trades", json=proposal(pair))
    assert refused.status_code == 403 and "collusion review" in refused.json()["detail"]
    assert security_db.trades.count_documents({"league_id": pair["league"]}) == 0
    security_db.trade_locks.update_one({"_id": lock}, {"$set": {"active": False}})
    sent = call(owner, "POST", "/trades", json=proposal(pair, message="fair deal?"))
    assert sent.status_code == 200, sent.text
    stored = security_db.trades.find_one({"league_id": pair["league"]})
    assert stored["status"] == "proposed" and stored["target_owner_id"] == pair["manager"]["id"] and stored["message"] == "fair deal?"
    assert stored["assets_offered"][0]["player_name"].startswith("Mine ") and stored["assets_requested"][0]["position"] == "D"


def test_a_trade_must_move_something_and_a_missing_team_is_reported(pair):
    owner = pair["owner"]
    empty = call(owner, "POST", "/trades", json={"league_id": pair["league"], "target_team_id": pair["theirs"], "assets_offered": [], "assets_requested": []})
    assert empty.status_code == 400 and "at least one player or draft pick" in empty.json()["detail"]
    ghost = call(owner, "POST", "/trades", json=proposal(pair, target_team_id=str(ObjectId())))
    assert ghost.status_code == 404 and "Target team" in ghost.json()["detail"]
    assert call(pair["manager"], "POST", "/trades", json=proposal(pair, league_id=str(ObjectId()))).status_code in (403, 404)


def test_only_the_recipient_snoozes_a_proposed_trade_and_the_window_is_capped(pair, security_db):
    owner, manager = pair["owner"], pair["manager"]
    trade = call(owner, "POST", "/trades", json=proposal(pair)).json()
    trade_id = trade.get("id") or trade.get("_id") or str(security_db.trades.find_one({"league_id": pair["league"]})["_id"])
    assert call(owner, "POST", f"/trades/{trade_id}/snooze", json={}).status_code == 403, "the sender cannot snooze their own proposal"
    snoozed = call(manager, "POST", f"/trades/{trade_id}/snooze", json={"hours": 1000})
    assert snoozed.status_code == 200 and snoozed.json()["hours"] == 168
    until = datetime.fromisoformat(security_db.trades.find_one({"_id": ObjectId(trade_id)})["snoozed_until_by"][manager["id"]])
    assert timedelta(days=6) < until - datetime.now(timezone.utc) <= timedelta(days=7)
    assert call(manager, "POST", f"/trades/{trade_id}/snooze", json={"hours": 0}).json()["hours"] == 24
    assert call(manager, "POST", f"/trades/{str(ObjectId())}/snooze", json={}).status_code == 404
    assert call(manager, "POST", "/trades/not-an-id/snooze", json={}).status_code == 400
    security_db.trades.update_one({"_id": ObjectId(trade_id)}, {"$set": {"status": "accepted"}})
    assert call(manager, "POST", f"/trades/{trade_id}/snooze", json={}).status_code == 400


def test_an_accepted_trade_processes_at_the_next_pacific_midnight_after_the_review_period():
    now = datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)
    assert _schedule_processing(now, 0) == now.isoformat()
    assert _schedule_processing(now, 24) == "2026-12-03T08:00:00+00:00"   # Dec 2 07:30 Pacific -> midnight Dec 3 Pacific
    assert _schedule_processing(now, 1) == "2026-12-02T08:00:00+00:00"
