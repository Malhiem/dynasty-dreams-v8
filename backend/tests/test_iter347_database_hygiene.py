"""The platform admin's clean-up of leftover test data. The sweep deletes data, so it only ever runs here against a scratch database."""
import asyncio
import os
import uuid

import requests
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import db_hygiene
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"hygiene_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def test_only_platform_admins_may_look_at_or_run_the_clean_up(security_users, security_db, monkeypatch):
    member, admin = security_users(), security_users()
    security_db.users.update_one({"_id": ObjectId(admin["id"])}, {"$set": {"role": "admin"}})
    call = lambda method, path, who=None: requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=30)
    assert call("GET", "/admin/db-hygiene/report").status_code == 401
    assert call("GET", "/admin/db-hygiene/report", member).status_code == 403
    assert call("POST", "/admin/db-hygiene/sweep", member).status_code == 403
    report = call("GET", "/admin/db-hygiene/report", admin).json()
    assert {"polluting_players", "ephemeral_leagues", "test_users", "zombie_drafts", "orphan_leagues", "orphan_teams", "total_players", "total_users"} <= set(report)
    assert report["test_users"] >= 2, "the test accounts made by this suite are exactly what it looks for"


def test_the_site_owners_email_counts_as_a_platform_admin(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "owner@example.org")
    assert db_hygiene._is_platform_admin({"email": "owner@example.org"}) is True
    assert db_hygiene._is_platform_admin({"email": "someone@example.org"}) is False
    assert db_hygiene._is_platform_admin({"role": "admin"}) is True
    assert db_hygiene._is_platform_admin(None) is False


def test_counts_and_sweep_remove_test_data_with_its_dependents_and_keep_real_data():
    async def scenario(db):
        real_user = str((await db.users.insert_one({"email": "real@gmail.com"})).inserted_id)
        test_user = str((await db.users.insert_one({"email": "tester@example.com"})).inserted_id)
        seeded_user = str((await db.users.insert_one({"email": "seed@gmail.com", "_test_seed": True})).inserted_id)
        real_league = str((await db.leagues.insert_one({"name": "Real league", "commissioner_id": real_user})).inserted_id)
        test_named = str((await db.leagues.insert_one({"name": "TEST_something", "commissioner_id": real_user})).inserted_id)
        iter_named = str((await db.leagues.insert_one({"name": "iter 231x-demo", "commissioner_id": real_user})).inserted_id)
        owned_by_test_user = str((await db.leagues.insert_one({"name": "Fine name", "commissioner_id": test_user})).inserted_id)
        orphan_league = str((await db.leagues.insert_one({"name": "Orphaned", "commissioner_id": str(ObjectId())})).inserted_id)
        polluting = str((await db.players.insert_one({"name": "TestPlayer One"})).inserted_id)
        seeded_player = str((await db.players.insert_one({"name": "Anyone", "_test_seed": True})).inserted_id)
        real_player = str((await db.players.insert_one({"name": "Connor McDavid"})).inserted_id)
        await db.teams.insert_many([
            {"league_id": real_league, "name": "Keeps", "owner_id": real_user, "roster": [polluting, real_player]},
            {"league_id": test_named, "name": "Goes with league"},
            {"league_id": owned_by_test_user, "name": "Goes with commissioner"},
            {"league_id": orphan_league, "name": "Goes with orphan"},
            {"league_id": str(ObjectId()), "name": "Orphan team"},
            {"league_id": real_league, "name": "Test user's team", "owner_id": test_user},
        ])
        for league_id in (test_named, iter_named, owned_by_test_user, orphan_league):
            await db.drafts.insert_one({"league_id": league_id, "status": "scheduled"})
            await db.waiver_claims.insert_one({"league_id": league_id, "player_id": real_player})
            await db.waiver_budgets.insert_one({"league_id": league_id})
            await db.team_invites.insert_one({"league_id": league_id})
            await db.league_invites.insert_one({"league_id": league_id})
        await db.waiver_claims.insert_one({"league_id": real_league, "player_id": polluting})
        await db.waiver_claims.insert_one({"league_id": real_league, "player_id": real_player})
        zombies = [(await db.drafts.insert_one({"league_id": real_league, "status": "active", "team_abbrs": team_abbrs})).inserted_id for team_abbrs in ([], None)]
        zombies.append((await db.drafts.insert_one({"league_id": real_league, "status": "active"})).inserted_id)
        healthy = (await db.drafts.insert_one({"league_id": real_league, "status": "active", "team_abbrs": ["AAA"]})).inserted_id

        # The suite stamps every inserted document `_test_seed`, which is the very thing being counted: clear it, then keep it only where intended.
        for coll in (db.users, db.leagues, db.players):
            await coll.update_many({}, {"$unset": {"_test_seed": ""}})
        await db.users.update_one({"_id": ObjectId(seeded_user)}, {"$set": {"_test_seed": True}})
        await db.players.update_one({"_id": ObjectId(seeded_player)}, {"$set": {"_test_seed": True}})
        before = await db_hygiene._gather_counts(db)
        assert (before["polluting_players"], before["ephemeral_leagues"], before["test_users"], before["zombie_drafts"]) == (2, 2, 2, 3)
        assert (before["orphan_leagues"], before["orphan_teams"]) == (1, 1)
        assert before["total_players"] == 3 and before["total_users"] == 3 and before["total_leagues"] == 5

        gone = await db_hygiene._sweep_all(db)
        assert gone["players"] == 2 and gone["teams_pulled_roster_entries"] == 1
        assert gone["leagues"] == 4 and gone["users"] == 2 and gone["drafts_archived"] == 3
        assert gone["drafts"] == 4 and gone["waiver_budgets"] == 4 and gone["team_invites"] == 4 and gone["league_invites"] == 4
        assert gone["waiver_claims"] == 5 and gone["teams"] == 5

        assert [d["name"] async for d in db.leagues.find()] == ["Real league"]
        assert [d["name"] async for d in db.players.find()] == ["Connor McDavid"]
        assert [d["email"] async for d in db.users.find()] == ["real@gmail.com"]
        keeper = await db.teams.find_one({"name": "Keeps"})
        assert keeper["roster"] == [real_player], "swept players leave rosters"
        assert await db.teams.count_documents({}) == 1
        statuses = {d["_id"]: d["status"] async for d in db.drafts.find({"league_id": real_league})}
        assert all(statuses[z] == "archived" for z in zombies) and statuses[healthy] == "active"
        after = await db_hygiene._gather_counts(db)
        assert (after["polluting_players"], after["ephemeral_leagues"], after["test_users"], after["zombie_drafts"], after["orphan_leagues"], after["orphan_teams"]) == (0,) * 6
        assert (await db_hygiene._sweep_all(db))["leagues"] == 0, "a second sweep finds nothing"
    run(scenario)


def test_player_names_that_look_like_test_fixtures_are_recognised_and_real_names_are_not():
    import re
    pattern = re.compile(db_hygiene.PLAYER_NAME_REGEX, re.IGNORECASE)
    for name in ("ForceP 1", "WaiverTarget9", "RollbackP-ab12cd", "Iter 231x Player", "NHL Veteran Forward", "Waiver Player 3"):
        assert pattern.match(name), name
    for name in ("Auston Matthews", "Matt Waiver", "Forced Smith"):
        assert not pattern.match(name), name
    league = re.compile(db_hygiene.LEAGUE_NAME_REGEX, re.IGNORECASE)
    assert league.search("TEST_abc") and league.search("iter 301-x") and not league.search("My Iteration League")
