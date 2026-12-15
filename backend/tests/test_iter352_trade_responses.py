"""Answering a trade offer: accept (starts the review window), reject (with a reason), counter (new offer back), and who may answer."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


@pytest.fixture
def offer(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    rival, bystander = security_users(), security_users()
    tag = uuid.uuid4().hex[:6]
    mine = str(db.players.insert_one({"name": f"Offer Mine {tag}", "position": "C", "salary": 1_000_000, "points": 5}).inserted_id)
    theirs = str(db.players.insert_one({"name": f"Offer Theirs {tag}", "position": "D", "salary": 1_000_000}).inserted_id)
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"name": "Proposers", "roster": [mine]}})
    rival_team = str(db.teams.insert_one({"league_id": league_id, "name": "Recipients", "owner_id": rival["id"], "co_owner_ids": [bystander["id"]], "roster": [theirs]}).inserted_id)
    made = []
    def propose(**fields):
        doc = {"league_id": league_id, "status": "proposed", "proposer_team_id": private_team["id"], "target_team_id": rival_team, "proposer_team_name": "Proposers",
               "target_team_name": "Recipients", "proposer_id": private_team["owner"]["id"], "target_owner_id": rival["id"],
               "assets_offered": [{"asset_type": "player", "player_id": mine}], "assets_requested": [{"asset_type": "player", "player_id": theirs}], **fields}
        made.append(db.trades.insert_one(doc).inserted_id)
        return str(made[-1])
    yield {"db": db, "league_id": league_id, "proposer": private_team["owner"], "recipient": rival, "co_owner": bystander, "outsider": security_users(), "mine": mine, "theirs": theirs,
           "propose": propose, "rival_team": rival_team, "my_team": private_team["id"]}
    db.trades.delete_many({"league_id": league_id})
    db.players.delete_many({"_id": {"$in": [ObjectId(mine), ObjectId(theirs)]}})
    db.notifications.delete_many({"league_id": league_id})


def respond(offer, trade_id, body, who="recipient"):
    return requests.post(f"{API_URL}/api/trades/{trade_id}/respond", json=body, headers=offer[who]["headers"], timeout=30)


def test_accepting_moves_the_trade_into_the_review_window_and_tells_the_proposer(offer):
    trade_id = offer["propose"](_review_period_hours=24)
    done = respond(offer, trade_id, {"action": "accept"})
    assert done.status_code == 200 and done.json()["status"] == "pending" and done.json()["processes_at"]
    row = offer["db"].trades.find_one({"_id": ObjectId(trade_id)})
    assert row["status"] == "pending" and row["response_action"] == "accept" and row["responded_by"] == offer["recipient"]["id"]
    note = offer["db"].notifications.find_one({"user_id": offer["proposer"]["id"], "title": "Trade Accepted — Pending Review"})
    assert note and "24h" in note["message"]
    assert respond(offer, trade_id, {"action": "reject"}).status_code == 400, "only a proposed trade can be answered"


def test_a_co_owner_may_answer_but_nobody_else_can(offer):
    trade_id = offer["propose"]()
    assert respond(offer, trade_id, {"action": "accept"}, "outsider").status_code == 403
    assert respond(offer, trade_id, {"action": "accept"}, "proposer").status_code == 403, "the proposer cannot accept their own offer"
    assert respond(offer, trade_id, {"action": "accept"}, "co_owner").status_code == 200
    assert offer["db"].trades.find_one({"_id": ObjectId(trade_id)})["processes_at"]


def test_bad_answers_are_refused_before_anything_changes(offer):
    trade_id = offer["propose"]()
    assert respond(offer, trade_id, {"action": "maybe"}).status_code == 400
    assert respond(offer, trade_id, {}).status_code == 400
    assert respond(offer, str(ObjectId()), {"action": "accept"}).status_code == 404
    assert respond(offer, "not-an-id", {"action": "accept"}).status_code == 404
    assert offer["db"].trades.find_one({"_id": ObjectId(trade_id)})["status"] == "proposed"
    lost = offer["propose"](target_team_id=str(ObjectId()))
    assert respond(offer, lost, {"action": "accept"}).status_code == 404


def test_an_offer_left_unanswered_past_its_deadline_expires_instead_of_being_accepted(offer):
    trade_id = offer["propose"](response_expires_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    late = respond(offer, trade_id, {"action": "accept"})
    assert late.status_code == 400 and "expired" in late.text
    assert offer["db"].trades.find_one({"_id": ObjectId(trade_id)})["status"] == "expired"


def test_rejecting_records_the_reason_and_tells_the_proposer(offer):
    trade_id = offer["propose"]()
    done = respond(offer, trade_id, {"action": "reject", "reason": "  Too light  "})
    assert done.status_code == 200 and done.json() == {**done.json(), "status": "rejected", "rejected_reason": "Too light"}
    assert offer["db"].trades.find_one({"_id": ObjectId(trade_id)})["status"] == "rejected"
    note = offer["db"].notifications.find_one({"user_id": offer["proposer"]["id"], "title": "Trade Rejected"})
    assert note and 'Reason: "Too light"' in note["message"]
    blank = offer["propose"]()
    plain = respond(offer, blank, {"action": "reject"}).json()
    assert plain["rejected_reason"] is None


def test_a_counter_retires_the_original_and_sends_a_swapped_offer_back(offer):
    trade_id = offer["propose"](_review_period_hours=12, counter_depth=0)
    empty = respond(offer, trade_id, {"action": "counter", "assets_offered": [], "assets_requested": []})
    assert empty.status_code == 400
    counter = respond(offer, trade_id, {"action": "counter", "message": "  How about this?  ",
                                        "assets_offered": [{"asset_type": "player", "player_id": offer["theirs"]}],
                                        "assets_requested": [{"asset_type": "player", "player_id": offer["mine"]}]})
    assert counter.status_code == 200 and counter.json()["status"] == "countered", counter.text
    counter_id = counter.json()["counter_trade_id"]
    db = offer["db"]
    assert db.trades.find_one({"_id": ObjectId(trade_id)})["countered_by_trade_id"] == counter_id
    new = db.trades.find_one({"_id": ObjectId(counter_id)})
    assert new["status"] == "proposed" and new["proposer_team_id"] == offer["rival_team"] and new["target_team_id"] == offer["my_team"]
    assert new["proposer_id"] == offer["recipient"]["id"] and new["target_owner_id"] == offer["proposer"]["id"]
    assert new["message"] == "How about this?" and new["countered_from"] == trade_id and new["counter_depth"] == 1 and new["counter_thread_root"] == trade_id
    assert new["assets_offered"][0]["player_name"].startswith("Offer Theirs") and new["_review_period_hours"] == 12
    assert db.notifications.find_one({"user_id": offer["proposer"]["id"], "title": "Counter Offer Received"})
    again = respond(offer, counter_id, {"action": "counter", "assets_offered": [{"asset_type": "player", "player_id": offer["mine"]}], "assets_requested": []}, "proposer")
    assert again.status_code == 200
    third = db.trades.find_one({"_id": ObjectId(again.json()["counter_trade_id"])})
    assert third["counter_depth"] == 2 and third["counter_thread_root"] == trade_id
