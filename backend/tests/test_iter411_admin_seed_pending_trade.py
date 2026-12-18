"""The admin helper that seeds demo trades picks teams and players sensibly and refuses a league it cannot use."""
import os
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"headers": {"Authorization": f"Bearer {token}"}}


def seed(user, **body):
    return requests.post(f"{API_URL}/api/admin/seed/pending-trade", headers=user["headers"], json=body, timeout=30)


def test_a_missing_league_or_a_league_with_one_team_cannot_be_seeded(admin, private_team, security_db):
    league = private_team["league_id"]
    assert seed(admin, league_id=str(ObjectId())).status_code == 404
    security_db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(private_team["id"])}})
    refused = seed(admin, league_id=league)
    assert refused.status_code == 400 and "at least 2 teams" in refused.json()["detail"]
    assert seed(private_team["owner"], league_id=league).status_code in (401, 403)


def test_the_seed_uses_roster_players_unless_told_otherwise_and_can_skip_the_finished_trades(admin, private_team, security_db):
    league, mine = private_team["league_id"], private_team["id"]
    tag = uuid.uuid4().hex[:8]
    security_db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(mine)}})
    theirs = str(security_db.teams.insert_one({"league_id": league, "name": f"Theirs {tag}", "owner_id": "other", "roster": []}).inserted_id)
    ours_player = security_db.players.insert_one({"name": f"Ours {tag}", "position": "C", "nhl_team": "AAA"}).inserted_id
    theirs_player = security_db.players.insert_one({"name": f"Theirs {tag}", "position": "D", "primary_position": "D"}).inserted_id
    chosen = security_db.players.insert_one({"name": f"Chosen {tag}", "position": "G"}).inserted_id
    security_db.rosters.insert_one({"team_id": mine, "players": ["not-an-id", str(ObjectId()), str(ours_player)]})
    security_db.rosters.insert_one({"team_id": theirs, "players": [str(theirs_player)]})
    try:
        body = seed(admin, league_id=league, proposer_team_id=mine, target_team_id=theirs).json()
        assert body["target_team"] == f"Theirs {tag}" and set(body["trades"]) == {"pending", "vetoed", "executed"}
        pending = security_db.trades.find_one({"_id": ObjectId(body["trades"]["pending"])})
        assert pending["proposer_assets"][0]["player_id"] == str(ours_player) and pending["target_assets"][0]["player_id"] == str(theirs_player)
        assert pending["status"] == "pending" and pending["target_assets"][0]["position"] == "D" and "processed_at" not in pending
        assert security_db.trades.find_one({"_id": ObjectId(body["trades"]["executed"])})["processed_at"]

        single = seed(admin, league_id=league, proposer_player_id=str(chosen), target_team_id="not-a-team-here", seed_terminal_fixtures=False).json()
        assert set(single["trades"]) == {"pending"}
        again = security_db.trades.find_one({"_id": ObjectId(single["trades"]["pending"])})
        assert again["proposer_assets"][0]["player_id"] == str(chosen) and again["proposer_team_id"] != again["target_team_id"]
    finally:
        security_db.trades.delete_many({"league_id": league})
        security_db.rosters.delete_many({"team_id": {"$in": [mine, theirs]}})
        security_db.players.delete_many({"name": {"$regex": f" {tag}$"}})
        security_db.teams.delete_one({"_id": ObjectId(theirs)})
