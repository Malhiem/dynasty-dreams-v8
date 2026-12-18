"""In-draft pick trades: the counter-offer, league review votes, commissioner overrides, execution and the review timer."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _call(method, path, headers=None, **kwargs):
    return getattr(requests, method)(f"{API_URL}/api{path}", headers=headers or {}, timeout=20, **kwargs)


def _iso(**delta):
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat()


@pytest.fixture
def world(private_team, security_users, security_db):
    """League with three teams. P (owned by the commissioner) trades with R (another manager); T is a third team.

    P gives pick P1 and player p1; R gives player p2. The trade is awaiting R, the way a fresh proposal is.
    """
    league_id = private_team["league_id"]
    commissioner, other = private_team["owner"], security_users()
    players = [str(security_db.players.insert_one({"name": f"TEST_iter321_{i}", "position": "C", "team": "TOR"}).inserted_id) for i in range(3)]
    p_team, r_team = private_team["id"], str(security_db.teams.insert_one(
        {"league_id": league_id, "name": "Team R", "owner_id": other["id"], "roster": [players[1]]}).inserted_id)
    t_team = str(security_db.teams.insert_one({"league_id": league_id, "name": "Team T", "roster": []}).inserted_id)
    security_db.teams.update_one({"_id": ObjectId(p_team)}, {"$set": {"roster": [players[0]], "name": "Team P"}})
    pick = str(security_db.draft_picks.insert_one({"league_id": league_id, "year": 2027, "round": 1, "pick": 3,
                                                   "current_team_id": p_team, "current_team_name": "Team P"}).inserted_id)

    def trade(**fields):
        doc = {"league_id": league_id, "is_in_draft_pick_trade": True, "status": "pending_acceptance",
               "proposer_team_id": p_team, "receiver_team_id": r_team, "awaiting_team_id": r_team,
               "proposer_assets": [{"type": "pick", "pick_id": pick, "year": 2027, "round": "R1"},
                                   {"type": "player", "player_id": players[0]}],
               "receiver_assets": [{"type": "player", "player_id": players[1]}], **fields}
        return str(security_db.trades.insert_one(doc).inserted_id)

    try:
        yield {"league_id": league_id, "commissioner": commissioner["headers"], "other": other["headers"], "players": players,
               "p": p_team, "r": r_team, "t": t_team, "pick": pick, "trade": trade, "db": security_db}
    finally:
        for collection in ("trades", "draft_picks", "drafts", "activity_feed", "roster_change_log"):
            security_db[collection].delete_many({"league_id": league_id})
        security_db.players.delete_many({"_id": {"$in": [ObjectId(p) for p in players]}})


def _one_vote_short_of_a_majority(world):
    """Votes already cast so that the next vote of the same kind reaches the league's majority."""
    majority = world["db"].teams.count_documents({"league_id": world["league_id"]}) // 2 + 1
    cast = majority - 1
    return {"approve": cast, "veto": cast, "voters": [f"voter{i}" for i in range(cast)],
            "choices": {f"voter{i}": "approve" for i in range(cast)}}


def _path(world, trade_id, action=""):
    return f"/drafts/{world['league_id']}/pick-trade/{trade_id}{action}"


# ---------------------------------------------------------------- counter-offer (edit)

def test_the_awaited_team_counters_and_the_trade_goes_back_to_the_other_side(world):
    trade_id = world["trade"]()
    new_assets = {"proposer_assets": [{"type": "pick", "pick_id": world["pick"], "year": 2027, "round": "R1"}],
                  "receiver_assets": [], "response_deadline": "1d"}
    response = _call("post", _path(world, trade_id, "/edit"), world["other"], json=new_assets)
    assert response.status_code == 200, response.text
    assert response.json() == {"trade_id": trade_id, "status": "pending_acceptance", "awaiting_team_id": world["p"]}
    stored = world["db"].trades.find_one({"_id": ObjectId(trade_id)})
    assert stored["awaiting_team_id"] == world["p"] and stored["last_edited_by_team_id"] == world["r"]
    assert stored["revision"] == 1 and stored["receiver_assets"] == [] and stored["response_deadline"] == "1d"


@pytest.mark.parametrize("body, message", [
    ([], "Invalid trade payload"),
    ({"proposer_assets": "x", "receiver_assets": []}, "must be lists"),
    ({"proposer_assets": ["x"], "receiver_assets": []}, "must be objects"),
    ({"proposer_assets": [{"type": "player", "player_id": "p"}], "receiver_assets": []}, "At least one pick"),
])
def test_a_counter_offer_with_malformed_assets_is_refused(world, body, message):
    trade_id = world["trade"]()
    response = _call("post", _path(world, trade_id, "/edit"), world["other"], json=body)
    assert response.status_code == 400 and message in response.text


def test_a_counter_cannot_offer_a_player_the_giving_team_does_not_have(world):
    trade_id = world["trade"]()
    stranger_player = world["players"][2]
    body = {"proposer_assets": [{"type": "pick", "year": 2027}, {"type": "player", "player_id": stranger_player}], "receiver_assets": []}
    response = _call("post", _path(world, trade_id, "/edit"), world["other"], json=body)
    assert response.status_code == 400 and "not on that team's roster" in response.text


def test_a_counter_with_an_unknown_deadline_is_refused_and_changes_nothing(world):
    trade_id = world["trade"]()
    body = {"proposer_assets": [{"type": "pick", "year": 2027}], "receiver_assets": [], "response_deadline": "whenever"}
    assert _call("post", _path(world, trade_id, "/edit"), world["other"], json=body).status_code == 400
    assert world["db"].trades.find_one({"_id": ObjectId(trade_id)})["awaiting_team_id"] == world["r"]


def test_a_counter_fails_when_one_of_the_teams_is_gone(world):
    trade_id = world["trade"]()
    world["db"].trades.update_one({"_id": ObjectId(trade_id)}, {"$set": {"proposer_team_id": str(ObjectId())}})
    body = {"proposer_assets": [{"type": "pick", "year": 2027}], "receiver_assets": []}
    assert _call("post", _path(world, trade_id, "/edit"), world["other"], json=body).status_code == 404


def test_only_the_awaited_team_can_respond_and_only_while_the_trade_is_awaiting(world):
    trade_id = world["trade"]()
    body = {"proposer_assets": [{"type": "pick", "year": 2027}], "receiver_assets": []}
    for action in ("/edit", "/accept", "/decline"):
        assert _call("post", _path(world, trade_id, action), world["commissioner"], json=body).status_code == 403, action
        assert _call("post", _path(world, str(ObjectId()), action), world["other"], json=body).status_code == 404, action
        assert _call("post", _path(world, "not-an-id", action), world["other"], json=body).status_code == 404, action
    done = world["trade"](status="declined")
    assert _call("post", _path(world, done, "/accept"), world["other"]).status_code == 400


def test_accepting_opens_the_review_window_and_declining_closes_the_trade(world):
    world["db"].leagues.update_one({"_id": ObjectId(world["league_id"])}, {"$set": {"draft_trade_review_minutes": 10}})
    accepted = _call("post", _path(world, world["trade"](), "/accept"), world["other"])
    assert accepted.status_code == 200 and accepted.json()["status"] == "pending_draft_review"
    expires = datetime.fromisoformat(accepted.json()["review_expires_at"])
    assert timedelta(minutes=9) < expires - datetime.now(timezone.utc) < timedelta(minutes=11)

    declined_id = world["trade"]()
    assert _call("post", _path(world, declined_id, "/decline"), world["other"]).json() == {"trade_id": declined_id, "status": "declined"}


def test_accept_rechecks_the_assets_and_refuses_when_a_team_is_missing(world):
    moved = world["trade"](proposer_assets=[{"type": "pick", "year": 2027}, {"type": "player", "player_id": world["players"][2]}])
    assert _call("post", _path(world, moved, "/accept"), world["other"]).status_code == 400
    ghost = world["trade"](receiver_team_id=str(ObjectId()))
    assert _call("post", _path(world, ghost, "/accept"), world["other"]).status_code == 404


def test_reading_a_pick_trade_says_whether_the_caller_can_respond(world):
    trade_id = world["trade"](votes={"approve": 1, "veto": 0})
    other = _call("get", _path(world, trade_id), world["other"]).json()
    commissioner = _call("get", _path(world, trade_id), world["commissioner"]).json()
    assert other["can_respond"] is True and commissioner["can_respond"] is False
    assert other["status"] == "pending_acceptance" and other["votes"] == {"approve": 1, "veto": 0}
    assert _call("get", _path(world, str(ObjectId())), world["other"]).status_code == 404
    reviewed = world["trade"](status="pending_draft_review")
    assert _call("get", _path(world, reviewed), world["other"]).json()["can_respond"] is False
    broken = world["trade"](awaiting_team_id="not-an-id")
    assert _call("get", _path(world, broken), world["other"]).json()["can_respond"] is False


# ---------------------------------------------------------------- league review votes

def test_votes_are_validated_counted_and_can_be_changed(world):
    trade_id = world["trade"](status="pending_draft_review", review_expires_at=_iso(minutes=30))
    vote = lambda who, choice: _call("post", _path(world, trade_id, "/vote"), world[who], json={"choice": choice})
    assert vote("other", "maybe").status_code == 400
    assert _call("post", _path(world, str(ObjectId()), "/vote"), world["other"], json={"choice": "approve"}).status_code == 404
    assert _call("post", _path(world, world["trade"](), "/vote"), world["other"], json={"choice": "approve"}).status_code == 400

    first = vote("other", "approve").json()
    assert first["votes"]["approve"] == 1 and first["decision"] is None
    assert vote("other", "approve").json()["noop"] is True, "voting the same way twice changes nothing"
    flipped = vote("other", "veto").json()
    assert flipped["votes"]["approve"] == 0 and flipped["votes"]["veto"] == 1, "a changed vote moves, it is not added"


def test_a_veto_majority_vetoes_the_trade_at_once(world):
    trade_id = world["trade"](status="pending_draft_review", review_expires_at=_iso(minutes=30))
    votes = _one_vote_short_of_a_majority(world)
    votes.update(approve=0, choices={k: "veto" for k in votes["choices"]})
    world["db"].trades.update_one({"_id": ObjectId(trade_id)}, {"$set": {"votes": votes}})
    result = _call("post", _path(world, trade_id, "/vote"), world["other"], json={"choice": "veto"}).json()
    assert result["decision"] == "vetoed"   # the vote that reaches the league majority
    assert world["db"].trades.find_one({"_id": ObjectId(trade_id)})["status"] == "vetoed"


def test_a_majority_vote_trade_executes_when_enough_approve_and_waits_for_an_admin_otherwise(world):
    trade_id = world["trade"](status="pending_draft_review", post_review_action="majority_vote", review_expires_at=_iso(minutes=30),
                              votes={**_one_vote_short_of_a_majority(world), "veto": 0})
    result = _call("post", _path(world, trade_id, "/vote"), world["other"], json={"choice": "approve"}).json()
    assert result["decision"] == "approved" and result["execution"]["status"] == "executed"
    assert world["db"].trades.find_one({"_id": ObjectId(trade_id)})["status"] == "executed"

    admin_only = world["trade"](status="pending_draft_review", post_review_action="require_admin", review_expires_at=_iso(minutes=30),
                                votes={"approve": 5, "veto": 0, "voters": [], "choices": {}})
    waiting = _call("post", _path(world, admin_only, "/vote"), world["commissioner"], json={"choice": "approve"}).json()
    assert waiting["decision"] is None
    assert world["db"].trades.find_one({"_id": ObjectId(admin_only)})["status"] == "pending_draft_review"


# ---------------------------------------------------------------- execution

def test_executing_swaps_players_moves_picks_and_tells_the_league_who_is_on_the_clock(world):
    db = world["db"]
    db.drafts.insert_one({"league_id": world["league_id"], "status": "in_progress", "current_round": 1, "current_pick": 3})
    trade_id = world["trade"](status="pending_draft_review")
    result = _call("post", _path(world, trade_id, "/resolve"), world["commissioner"], json={"decision": "execute"})
    assert result.status_code == 200 and result.json()["status"] == "executed"

    assert db.teams.find_one({"_id": ObjectId(world["p"])})["roster"] == [world["players"][1]]
    assert db.teams.find_one({"_id": ObjectId(world["r"])})["roster"] == [world["players"][0]]
    moved = db.draft_picks.find_one({"_id": ObjectId(world["pick"])})
    assert moved["current_team_id"] == world["r"] and moved["current_team_name"] == "Team R"
    events = {e["event_type"] for e in db.activity_feed.find({"league_id": world["league_id"]})}
    assert events == {"draft_pick_trade_executed", "draft_pick_traded"}, "the pick on the clock changed hands, so the draft room is told"
    logged = list(db.roster_change_log.find({"league_id": world["league_id"]}))
    assert len(logged) == 4 and {row["source"] for row in logged} == {"trade"}, "both players were logged as removed and added"


def test_executing_tolerates_odd_pick_assets_and_leaves_a_player_already_moved_alone(world):
    db = world["db"]
    db.teams.update_one({"_id": ObjectId(world["r"])}, {"$set": {"roster": [world["players"][1], world["players"][0]]}})
    trade_id = world["trade"](status="pending_draft_review",
                              proposer_assets=[{"type": "pick", "pick_id": "garbage", "year": 2027, "round": "first"}, {"type": "player", "player_id": world["players"][0]}],
                              receiver_assets=[{"type": "pick", "year": 2027, "round": "R1"}])
    assert _call("post", _path(world, trade_id, "/resolve"), world["commissioner"], json={"decision": "execute"}).status_code == 200
    assert db.teams.find_one({"_id": ObjectId(world["r"])})["roster"].count(world["players"][0]) == 1, "no duplicate on the receiving roster"


def test_executing_fails_cleanly_when_a_team_has_been_deleted(world):
    trade_id = world["trade"](status="pending_draft_review", receiver_team_id=str(ObjectId()))
    assert _call("post", _path(world, trade_id, "/resolve"), world["commissioner"], json={"decision": "execute"}).status_code == 404


# ---------------------------------------------------------------- commissioner overrides

def test_resolve_is_for_commissioners_and_validates_its_input(world):
    trade_id = world["trade"](status="pending_draft_review")
    resolve = lambda who, body, tid=None: _call("post", _path(world, tid or trade_id, "/resolve"), world[who], json=body)
    assert _call("post", _path(world, trade_id, "/resolve"), json={"decision": "veto"}).status_code == 401
    assert resolve("other", {"decision": "veto"}).status_code == 403
    assert resolve("commissioner", {"decision": "nonsense"}).status_code == 400
    assert resolve("commissioner", {"decision": "veto"}, str(ObjectId())).status_code == 404
    unknown_league = _call("post", f"/drafts/{ObjectId()}/pick-trade/{trade_id}/resolve", world["commissioner"], json={"decision": "veto"})
    assert unknown_league.status_code == 404


def test_the_commissioner_can_veto_extend_and_pause_but_not_run_a_finished_trade(world):
    db = world["db"]
    resolve = lambda tid, body: _call("post", _path(world, tid, "/resolve"), world["commissioner"], json=body)

    vetoed = world["trade"](status="pending_acceptance")
    assert resolve(vetoed, {"decision": "veto"}).json() == {"trade_id": vetoed, "status": "vetoed"}
    stored = db.trades.find_one({"_id": ObjectId(vetoed)})
    assert stored["status"] == "vetoed" and stored["vetoed_by"]
    assert resolve(vetoed, {"decision": "veto"}).status_code == 400, "an already finished trade can't be vetoed again"
    assert resolve(vetoed, {"decision": "execute"}).status_code == 400, "nor executed"

    review = world["trade"](status="pending_draft_review", review_expires_at=_iso(minutes=1))
    extended = resolve(review, {"decision": "extend", "extra_minutes": 45}).json()
    assert timedelta(minutes=44) < datetime.fromisoformat(extended["review_expires_at"]) - datetime.now(timezone.utc) < timedelta(minutes=46)
    default = resolve(review, {"decision": "extend"}).json()
    assert timedelta(minutes=14) < datetime.fromisoformat(default["review_expires_at"]) - datetime.now(timezone.utc) < timedelta(minutes=16)

    draft_id = db.drafts.insert_one({"league_id": world["league_id"], "status": "in_progress"}).inserted_id
    assert resolve(review, {"decision": "pause"}).json() == {"trade_id": review, "draft_paused": True}
    paused = db.drafts.find_one({"_id": draft_id})
    assert paused["status"] == "paused" and paused["paused_reason"] == f"pick_trade_review:{review}"


# ---------------------------------------------------------------- the review timer

def _sweep(world):
    from routes.trades import _expire_pending_pick_trades

    async def run():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await _expire_pending_pick_trades(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(run())


def test_the_review_timer_applies_each_trades_post_review_policy(world):
    db = world["db"]
    expired = _iso(minutes=-1)
    ids = {
        "auto_ok": world["trade"](status="pending_draft_review", review_expires_at=expired, votes={"approve": 1, "veto": 0}),
        "auto_veto": world["trade"](status="pending_draft_review", review_expires_at=expired, votes={"approve": 0, "veto": 2}),
        "majority_yes": world["trade"](status="pending_draft_review", review_expires_at=expired, post_review_action="majority_vote",
                                       votes={"approve": 2, "veto": 1}),
        "majority_no": world["trade"](status="pending_draft_review", review_expires_at=expired, post_review_action="majority_vote",
                                      votes={"approve": 1, "veto": 1}),
        "extend": world["trade"](status="pending_draft_review", review_expires_at=expired, post_review_action="extend_timer"),
        "pause": world["trade"](status="pending_draft_review", review_expires_at=expired, post_review_action="pause_draft"),
        "admin": world["trade"](status="pending_draft_review", review_expires_at=expired, post_review_action="require_admin"),
        "not_yet": world["trade"](status="pending_draft_review", review_expires_at=_iso(minutes=20)),
    }
    draft_id = db.drafts.insert_one({"league_id": world["league_id"], "status": "in_progress"}).inserted_id
    # Trades execute one at a time against the same rosters, so give the ones that run their own empty assets.
    for name in ("auto_ok", "majority_yes"):
        db.trades.update_one({"_id": ObjectId(ids[name])}, {"$set": {"proposer_assets": [], "receiver_assets": []}})

    assert _sweep(world) == 7
    status = {name: db.trades.find_one({"_id": ObjectId(tid)}) for name, tid in ids.items()}
    assert status["auto_ok"]["status"] == "executed" and status["majority_yes"]["status"] == "executed"
    assert status["auto_veto"]["status"] == "vetoed" and status["auto_veto"]["vetoed_reason"] == "auto_timer_veto_majority"
    assert status["majority_no"]["status"] == "expired" and status["pause"]["status"] == "expired"
    assert status["extend"]["status"] == "pending_draft_review" and status["extend"]["post_review_action"] == "auto_execute"
    assert datetime.fromisoformat(status["extend"]["review_expires_at"]) > datetime.now(timezone.utc)
    assert status["admin"]["flagged_for_admin"] is True and status["admin"]["status"] == "pending_draft_review"
    assert status["not_yet"]["status"] == "pending_draft_review"
    assert db.drafts.find_one({"_id": draft_id})["status"] == "paused"
