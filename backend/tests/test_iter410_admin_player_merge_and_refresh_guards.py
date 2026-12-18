"""Merging duplicate players moves every roster spot and contract to the survivor; refreshes that need an upload are refused."""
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


def post(user, path, body):
    return requests.post(f"{API_URL}/api/admin/players/{path}", headers=user["headers"], json=body, timeout=30)


def new_player(db, name):
    return str(db.players.insert_one({"name": name, "position": "C", "team": "ZZZ", "is_prospect": False}).inserted_id)


def test_a_refresh_that_needs_an_upload_or_an_nhl_sync_is_pointed_to_the_right_route(admin, private_team):
    for source, hint in (("csv", "csv/preview"), ("nhl_api", "sync")):
        answer = post(admin, "refresh", {"source": source})
        assert answer.status_code == 400 and hint in answer.json()["detail"]
    assert post(admin, "refresh", {"source": "something-else"}).status_code == 422
    assert post(private_team["owner"], "refresh", {"source": "csv"}).status_code in (401, 403)


def test_merging_duplicates_moves_rosters_and_contracts_to_the_survivor_and_reports_what_it_skipped(admin, private_team, security_db):
    league, team = private_team["league_id"], private_team["id"]
    tag = uuid.uuid4().hex[:8]
    keep, dupe, other_dupe = (new_player(security_db, f"Merge {tag} {n}") for n in ("Keep", "Dupe", "Other"))
    security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"roster": [dupe, other_dupe]}})
    second = security_db.teams.insert_one({"league_id": league, "name": "Has both", "owner_id": "x", "roster": [dupe, keep]}).inserted_id
    security_db.contracts.insert_one({"player_id": dupe, "league_id": league, "team_id": team, "salary": 1.0})
    try:
        report = post(admin, "duplicates/merge", {"note": f"tidy {tag}", "merges": [
            {"keep_id": keep, "drop_ids": [dupe, keep, other_dupe]},
            {"keep_id": keep},                                    # nothing to drop
            {"keep_id": "not-an-id", "drop_ids": [dupe]},         # unreadable id
            {"keep_id": str(ObjectId()), "drop_ids": [dupe]},     # survivor does not exist
        ]}).json()
        assert report["ok"] is True and report["merged"] == 2 and report["roster_repointed"] == 2
        assert report["invalid_merges"] == 2 and any("not found" in e for e in report["errors"])
        assert sorted(security_db.teams.find_one({"_id": ObjectId(team)})["roster"]) == [keep]
        assert sorted(security_db.teams.find_one({"_id": second})["roster"]) == [keep], "the survivor is not added twice"
        assert security_db.players.count_documents({"_id": {"$in": [ObjectId(dupe), ObjectId(other_dupe)]}}) == 0
        assert security_db.players.count_documents({"_id": ObjectId(keep)}) == 1
        assert security_db.contracts.find_one({"league_id": league})["player_id"] == keep
        assert post(admin, "duplicates/merge", {"merges": []}).status_code == 422
        assert post(private_team["owner"], "duplicates/merge", {"merges": [{"keep_id": keep, "drop_ids": [dupe]}]}).status_code in (401, 403)
    finally:
        security_db.players.delete_many({"name": {"$regex": f"^Merge {tag}"}})
        security_db.teams.delete_one({"_id": second})
        security_db.contracts.delete_many({"league_id": league})
