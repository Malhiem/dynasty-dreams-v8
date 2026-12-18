"""Applying an NHL sync to the player table, and merging duplicate players without stranding anyone's roster."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest
import requests
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import admin_players
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

STARTED = datetime.now(timezone.utc)


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"sync_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


ADMIN = {"_id": "admin-1", "email": "admin@example.org", "role": "admin"}


def test_a_sync_inserts_new_players_with_a_birth_date_and_updates_the_changed_fields():
    async def scenario(db):
        moved = str((await db.players.insert_one({"name": "Mover", "team": "TOR", "position": "C", "age": 25, "is_prospect": True})).inserted_id)
        diff = {
            "new_players": [
                {"nhl_id": 1, "name": "Rookie One", "team": "MTL", "position": "LW", "birth_date": "2005-03-04", "age": 20},
                {"nhl_id": 2, "name": "No Birthday", "team": "MTL", "position": "LW"},
                {"nhl_id": 3, "name": "Pick Of The Candidates"},
            ],
            "age_changes": [{"existing_id": moved, "new_age": 26}, {"existing_id": moved}, {"existing_id": "not-an-id", "new_age": 1}],
            "team_changes": [{"existing_id": moved, "new_team": "OTT"}],
            "position_changes": [{"existing_id": moved, "new_position": "RW"}],
            "prospect_changes": [{"existing_id": moved, "new_is_prospect": False}],
        }
        candidates = {3: {"nhl_id": 3, "name": "Pick Of The Candidates", "team": "EDM", "position": "G", "birth_date": "2003-01-02", "shoots": "L", "headshot_url": None}}
        entry = await admin_players._apply_diff(db, ADMIN, diff, candidates, apply_all=True, apply_removed=False, note="nightly", started_at=STARTED)
        assert (entry["inserted"], entry["updated_age"], entry["updated_team"], entry["updated_position"], entry["updated_prospect"]) == (2, 1, 1, 1, 1)
        rookie = await db.players.find_one({"nhl_id": 1})
        assert rookie["birth_date"] == "2005-03-04" and rookie["date_of_birth"] == "2005-03-04" and rookie["draft_eligible_year"] and rookie["nhl_data_synced_at"]
        assert await db.players.find_one({"nhl_id": 2}) is None, "a player with no birth date is not added"
        candidate = await db.players.find_one({"nhl_id": 3})
        assert (candidate["team"], candidate["position"], candidate["shoots"]) == ("EDM", "G", "L") and "headshot_url" not in candidate
        row = await db.players.find_one({"_id": ObjectId(moved)})
        assert (row["age"], row["team"], row["position"], row["is_prospect"]) == (26, "OTT", "RW", False)
        audit = await db.player_admin_audit.find_one({"action": "refresh"})
        assert audit["note"] == "nightly" and audit["after"]["inserted"] == 2 and audit["actor_email"] == "admin@example.org"
    run(scenario)


def test_a_sync_never_deletes_a_rostered_player_and_a_duplicate_with_a_roster_is_kept():
    async def scenario(db):
        free = str((await db.players.insert_one({"name": "Retired"})).inserted_id)
        rostered = str((await db.players.insert_one({"name": "Retired but held"})).inserted_id)
        stale_free = str((await db.players.insert_one({"name": "Old copy"})).inserted_id)
        stale_held = str((await db.players.insert_one({"name": "Old held copy"})).inserted_id)
        await db.teams.insert_one({"roster": [rostered, stale_held]})
        diff = {"removed": [{"existing_id": free}, {"existing_id": rostered}, {"existing_id": "bad"}],
                "duplicates": [{"stale_id": stale_free}, {"stale_id": stale_held}, {}, {"stale_id": "bad"}]}
        entry = await admin_players._apply_diff(db, ADMIN, diff, {}, apply_all=False, apply_removed=True, note=None, started_at=STARTED)
        assert (entry["deleted"], entry["duplicates_merged"], entry["duplicates_skipped_on_roster"]) == (1, 1, 1)
        assert sorted([p["name"] async for p in db.players.find()]) == ["Old held copy", "Retired but held"]
        kept = await admin_players._apply_diff(db, ADMIN, {"removed": [{"existing_id": rostered}]}, {}, apply_all=False, apply_removed=False, note=None, started_at=STARTED)
        assert kept["deleted"] == 0, "removals only happen when asked for"
    run(scenario)


@pytest.fixture
def admin_call(security_users, security_db):
    admin, member = security_users(), security_users()
    security_db.users.update_one({"_id": ObjectId(admin["id"])}, {"$set": {"role": "admin"}})
    created = []
    def make(**fields):
        pid = str(security_db.players.insert_one({"name": f"Dup {uuid.uuid4().hex[:6]}", **fields}).inserted_id)
        created.append(pid)
        return pid
    def post(body, who="admin"):
        return requests.post(f"{API_URL}/api/admin/players/duplicates/merge", json=body, headers=(admin if who == "admin" else member)["headers"], timeout=20)
    yield type("Ctx", (), {"db": security_db, "make": staticmethod(make), "post": staticmethod(post), "admin": admin})
    security_db.players.delete_many({"_id": {"$in": [ObjectId(p) for p in created]}})
    security_db.teams.delete_many({"name": "Merge fixture team"})
    security_db.contracts.delete_many({"_merge_fixture": True})


def test_only_admins_merge_duplicates_and_rosters_follow_the_survivor(admin_call):
    db = admin_call.db
    keep, dup_free, dup_held = admin_call.make(), admin_call.make(), admin_call.make()
    assert admin_call.post({"merges": [{"keep_id": keep, "drop_ids": [dup_free]}]}, who="member").status_code == 403
    assert db.players.count_documents({"_id": ObjectId(dup_free)}) == 1
    team = str(db.teams.insert_one({"name": "Merge fixture team", "league_id": "L-merge", "roster": [dup_held, "other"]}).inserted_id)
    db.contracts.insert_one({"_merge_fixture": True, "player_id": dup_held, "aav": 1})
    done = admin_call.post({"note": "cleanup", "merges": [
        {"keep_id": keep, "drop_ids": [dup_free, dup_held, keep]},
        {"keep_id": keep},
        {"keep_id": "not-an-id", "drop_ids": ["x"]},
        {"keep_id": str(ObjectId()), "drop_ids": [dup_free]},
    ]})
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["merged"], body["roster_repointed"], body["invalid_merges"]) == (2, 1, 2) and len(body["errors"]) == 1 and "not found" in body["errors"][0]
    assert body["note"] == "cleanup"
    assert db.players.count_documents({"_id": {"$in": [ObjectId(dup_free), ObjectId(dup_held)]}}) == 0 and db.players.count_documents({"_id": ObjectId(keep)}) == 1
    assert sorted(db.teams.find_one({"_id": ObjectId(team)})["roster"]) == sorted(["other", keep])
    assert db.contracts.find_one({"_merge_fixture": True})["player_id"] == keep
    assert db.player_admin_audit.find_one({"action": "bulk", "note": "cleanup"})
    assert admin_call.post({"merges": []}).status_code == 422
