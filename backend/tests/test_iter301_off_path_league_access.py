"""League access where the league is named in the query or body, not the path, plus the gaps the matrix found.

The path-scoped routes are guarded by routes/scope_guard.py. Routes that take `league_id` as a query string or in a
JSON body are guarded by their own handlers, so each is called here as a signed-out caller and as a stranger (a signed-in
user with no team in the league) against a private league, and as a member where the answer must still work.

Runs only against the disposable stack (see security_http_fixtures.py).
"""
from datetime import datetime, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

UNKNOWN = "000000000000000000000001"


def _get(path, headers=None, **params):
    return requests.get(f"{API_URL}{path}", params=params, headers=headers or {}, timeout=30)


def _post(path, body, headers=None):
    return requests.post(f"{API_URL}{path}", json=body, headers=headers or {}, timeout=30)


@pytest.fixture
def world(private_team, security_db, security_users):
    """A private league with an owner (member), a stranger, a second team, a matchup, a thread and a pending trade."""
    league_id, owner, stranger = private_team["league_id"], private_team["owner"], security_users()
    other = security_db.teams.insert_one({
        "league_id": league_id, "name": "Other team", "owner_id": owner["id"], "owner_name": owner["username"],
        "roster": [], "lineup": {}, "wins": 0, "losses": 0, "ties": 0, "points_for": 0, "points_against": 0}).inserted_id
    now = datetime.now(timezone.utc)
    matchup = security_db.matchups.insert_one({
        "league_id": league_id, "week": 1, "status": "completed", "home_team_id": private_team["id"],
        "away_team_id": str(other), "home_score": 1, "away_score": 0}).inserted_id
    thread = security_db.forum_threads.insert_one({
        "league_id": league_id, "title": "t", "body": "b", "author_id": owner["id"], "created_at": now}).inserted_id
    trade = security_db.trades.insert_one({
        "league_id": league_id, "status": "proposed", "proposer_team_id": private_team["id"],
        "target_team_id": str(other), "assets_offered": [], "assets_requested": [], "created_at": now}).inserted_id
    try:
        yield {"league_id": league_id, "team_id": private_team["id"], "other_team_id": str(other), "owner": owner["headers"],
               "stranger": stranger["headers"], "matchup_id": str(matchup), "thread_id": str(thread), "trade_id": str(trade),
               "db": security_db}
    finally:
        security_db.matchups.delete_many({"league_id": league_id})
        security_db.forum_threads.delete_many({"league_id": league_id})
        security_db.forum_posts.delete_many({"thread_id": str(thread)})
        security_db.trades.delete_many({"league_id": league_id})
        security_db.chat_channels.delete_many({"league_id": league_id})
        security_db.teams.delete_many({"league_id": league_id})


# ── Fixed by the access matrix ───────────────────────────────────────────────────────────────────────────────────

def test_a_stranger_cannot_create_a_team_in_a_private_league(world):
    db, lid = world["db"], world["league_id"]
    before = db.leagues.find_one({"_id": ObjectId(lid)})["current_teams"]
    response = _post("/api/teams", {"name": "Intruder", "league_id": lid}, world["stranger"])
    assert response.status_code == 403, response.text
    assert db.teams.count_documents({"league_id": lid, "name": "Intruder"}) == 0
    assert db.leagues.find_one({"_id": ObjectId(lid)})["current_teams"] == before


def test_a_signed_out_caller_cannot_create_a_team(world):
    assert _post("/api/teams", {"name": "Nobody", "league_id": world["league_id"]}).status_code in (401, 403)


def test_the_commissioner_can_still_add_their_own_team_to_a_private_league(private_team, security_db):
    owner = private_team["owner"]
    security_db.teams.delete_many({"league_id": private_team["league_id"]})
    response = _post("/api/teams", {"name": "Commissioner team", "league_id": private_team["league_id"]}, owner["headers"])
    assert response.status_code == 200, response.text
    assert response.json()["owner_id"] == owner["id"]


def test_a_stranger_can_still_create_a_team_in_a_public_league(private_team, security_db, security_users):
    lid = private_team["league_id"]
    security_db.leagues.update_one({"_id": ObjectId(lid)}, {"$set": {"is_private": False}})
    response = _post("/api/teams", {"name": "Public joiner", "league_id": lid}, security_users()["headers"])
    assert response.status_code == 200, response.text


def test_conditional_trades_are_for_league_members(world):
    db, lid = world["db"], world["league_id"]
    db.trades.update_one({"_id": ObjectId(world["trade_id"])}, {"$set": {
        "status": "executed", "executed_at": datetime.now(timezone.utc),
        "pick_upgrades": [{"pick_id": UNKNOWN, "condition": {}, "applied_at": None}]}})
    assert _get("/api/trades/conditional", league_id=lid).status_code == 401
    assert _get("/api/trades/conditional", world["stranger"], league_id=lid).status_code == 403
    member = _get("/api/trades/conditional", world["owner"], league_id=lid)
    assert member.status_code == 200, member.text
    assert member.json()["count"] == 1


def test_player_usage_is_for_league_members(world):
    path = f"/api/players/{UNKNOWN}/usage"
    assert _get(path, league_id=world["league_id"]).status_code == 401
    assert _get(path, world["stranger"], league_id=world["league_id"]).status_code == 403
    assert _get(path, world["owner"], league_id=world["league_id"]).status_code == 200


def test_matchup_stars_are_for_league_members(world):
    lid = world["league_id"]
    assert _get("/api/matchup-stars", league_id=lid).status_code == 401
    assert _get("/api/matchup-stars", world["stranger"], league_id=lid).status_code == 403
    member = _get("/api/matchup-stars", world["owner"], league_id=lid)
    assert member.status_code == 200 and member.json()["league_id"] == lid


def test_score_adjustment_asks_who_you_are_before_looking_up_the_matchup(world):
    body = {"home_adjustment": 1, "away_adjustment": 0, "reason": "probe"}
    for matchup_id in (world["matchup_id"], UNKNOWN):  # a real and an unknown id must answer the same
        assert _post(f"/api/matchups/{matchup_id}/score-adjustment", body).status_code == 401
    assert _post(f"/api/matchups/{world['matchup_id']}/score-adjustment", body, world["stranger"]).status_code == 403


@pytest.mark.parametrize("path", ["/api/auth/forgot-password", "/api/auth/reset-password"])
@pytest.mark.parametrize("body", [{}, {"email": 5}, [], "not an object"])
def test_password_reset_routes_reject_a_wrong_body_with_422(path, body):
    response = requests.post(f"{API_URL}{path}", json=body, timeout=20)
    assert response.status_code == 422, response.text


def test_password_reset_routes_reject_a_body_that_is_not_json():
    for path in ("/api/auth/forgot-password", "/api/auth/reset-password"):
        response = requests.post(f"{API_URL}{path}", data="{not json", headers={"Content-Type": "application/json"}, timeout=20)
        assert response.status_code == 422, response.text


def test_the_public_league_list_leaves_private_leagues_out(world):
    ids = [lg.get("id") or lg.get("_id") for lg in _get("/api/leagues").json()]
    assert world["league_id"] not in ids
    listed = _get("/api/public-leagues").json()["leagues"]
    assert world["league_id"] not in [lg["id"] for lg in listed]


# ── Routes whose body the matrix cannot build ───────────────────────────────────────────────────────────────────

def _two_players(db):
    return [str(p["_id"]) for p in db.players.find({}, {"_id": 1}).limit(2)]


def test_chat_routes_refuse_a_stranger(world):
    lid = world["league_id"]
    for path, body in (("/api/chat/channels", {"league_id": lid, "name": "probe"}),
                       ("/api/chat/group-dm", {"league_id": lid, "team_ids": [world["team_id"], world["other_team_id"], UNKNOWN]})):
        assert _post(path, body).status_code == 401, path
        assert _post(path, body, world["stranger"]).status_code in (403, 404), path
    assert world["db"].chat_channels.count_documents({"league_id": lid}) == 0


def test_forum_routes_refuse_a_stranger(world):
    lid, tid = world["league_id"], world["thread_id"]
    new_thread = {"league_id": lid, "title": "probe", "body": "probe"}
    assert _post("/api/forum/threads", new_thread).status_code == 401
    assert _post("/api/forum/threads", new_thread, world["stranger"]).status_code in (403, 404)
    reply = {"body": "probe"}
    assert _post(f"/api/forum/threads/{tid}/posts", reply).status_code == 401
    assert _post(f"/api/forum/threads/{tid}/posts", reply, world["stranger"]).status_code in (403, 404)
    assert world["db"].forum_threads.count_documents({"league_id": lid}) == 1
    assert world["db"].forum_posts.count_documents({"thread_id": tid}) == 0
    # a member can still post
    assert _post(f"/api/forum/threads/{tid}/posts", reply, world["owner"]).status_code == 200


def test_trade_routes_refuse_a_stranger(world):
    lid, mine, theirs = world["league_id"], world["team_id"], world["other_team_id"]
    players = _two_players(world["db"])
    asset = {"asset_type": "player", "player_id": players[0] if players else UNKNOWN}
    proposal = {"league_id": lid, "target_team_id": theirs, "assets_offered": [asset], "assets_requested": [asset]}
    multi = {"league_id": lid, "parties": [{"team_id": mine, "sends": [asset]}, {"team_id": theirs, "receives": [asset]}]}
    for path, body in (("/api/trades", proposal), ("/api/trades/multi", multi),
                       (f"/api/trades/{world['trade_id']}/respond", {"action": "reject"})):
        assert _post(path, body).status_code == 401, path
        assert _post(path, body, world["stranger"]).status_code in (403, 404), path
    assert world["db"].trades.count_documents({"league_id": lid}) == 1  # only the seeded one
    assert world["db"].trades.find_one({"_id": ObjectId(world["trade_id"])})["status"] == "proposed"


def test_ownership_bulk_needs_membership_when_a_league_is_given(world):
    body = {"player_ids": [UNKNOWN], "league_id": world["league_id"]}
    assert _post("/api/players/ownership-bulk", body).status_code == 401
    assert _post("/api/players/ownership-bulk", body, world["stranger"]).status_code == 403
    assert _post("/api/players/ownership-bulk", body, world["owner"]).status_code == 200
