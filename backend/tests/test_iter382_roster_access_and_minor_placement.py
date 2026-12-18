"""Who counts as a member for a team's roster, and when a newly added prospect is placed straight into the minors pool."""
import asyncio
import os
import uuid

import pytest
from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from routes import roster


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"roster_access_{uuid.uuid4().hex[:10]}"]
    state = {"user": {"_id": "caller"}}

    async def current_user(request):
        return state["user"]

    monkeypatch.setattr(roster, "_deps", {"db": db, "get_current_user": current_user})
    try:
        yield {"db": db, "state": state, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def allowed(world, team, **user):
    world["state"]["user"] = {"_id": "caller", **user}
    try:
        return world["run"](roster._require_league_member_for_team(None, team)) is not None
    except HTTPException as refusal:
        assert refusal.status_code == 403 and refusal.detail == "Not a member of this league"
        return False


def test_a_teams_roster_is_open_to_its_owners_the_leagues_managers_and_any_member_of_that_league(world):
    db, run = world["db"], world["run"]
    league = str(run(db.leagues.insert_one({"commissioner_id": "boss", "owner_id": "founder", "admin_ids": ["deputy", 7]})).inserted_id)
    team = {"_id": ObjectId(), "league_id": league, "owner_id": "caller", "co_owner_ids": []}
    assert allowed(world, {**team, "owner_id": "someone"}, roles=["admin"]) is True, "platform admins"
    assert allowed(world, team) is True
    assert allowed(world, {**team, "owner_id": "x", "co_owner_ids": ["", "caller"]}) is True
    for manager in ("boss", "founder", "deputy"):
        world["state"]["user"] = {"_id": manager}
        assert run(roster._require_league_member_for_team(None, {**team, "owner_id": "x"}))["_id"] == manager
    assert allowed(world, {**team, "owner_id": "x"}) is False, "a stranger with no team in the league"
    run(db.teams.insert_one({"league_id": league, "owner_id": "caller"}))
    assert allowed(world, {**team, "owner_id": "x"}) is True, "any manager in the league may look at a teammate's roster"
    run(db.teams.insert_one({"league_id": league, "owner_id": "x", "co_owner_ids": ["co-only"]}))
    world["state"]["user"] = {"_id": "co-only"}
    assert run(roster._require_league_member_for_team(None, {**team, "owner_id": "x"})) is not None


def test_teams_with_broken_league_references_refuse_strangers_without_crashing(world):
    base = {"_id": ObjectId(), "owner_id": "x"}
    assert allowed(world, {**base, "league_id": "not-an-object-id"}) is False
    assert allowed(world, {**base, "league_id": str(ObjectId())}) is False
    assert allowed(world, {**base}) is False


def test_a_prospect_goes_straight_to_the_minors_only_when_he_qualifies_and_there_is_room(world):
    league = {"minors_spots": 2, "minors_max_age": 22, "minors_max_games": 100}
    prospect = {"name": "Kid", "position": "C", "age": 19, "career_games_played": 3}
    veteran = {"name": "Vet", "position": "C", "age": 31, "career_games_played": 900}
    pick = roster._resolve_minor_auto_section
    assert pick(None, prospect, {}) is None
    assert pick({"minors_spots": 0}, prospect, {}) is None
    assert pick(league, prospect, {}) == "minors"
    assert pick(league, veteran, {}) is None
    full = {"lineup": {"a": {"section": "minors"}, "b": {"section": "minors"}, "c": {"section": "bench"}, "d": "junk"}}
    assert pick(league, prospect, full) is None, "the pool is full"
    assert pick(league, prospect, {"lineup": {"a": {"section": "minors"}}}) == "minors"
    split = {**league, "minors_split_enabled": True, "minors_skater_spots": 1, "minors_goalie_spots": 1}
    goalie = {**prospect, "position": "G"}
    goalie_taken = {"lineup": {"a": {"section": "minors", "slot": "MIN_G"}}}
    skater_taken = {"lineup": {"a": {"section": "minors", "slot": "MIN_S"}}}
    roomy = {**split, "minors_spots": 3}
    assert pick(roomy, goalie, goalie_taken) is None, "the goalie pool is full"
    assert pick(roomy, prospect, goalie_taken) == "minors", "a skater still has room"
    assert pick(roomy, prospect, skater_taken) is None, "the skater pool is full"
    assert pick(roomy, goalie, skater_taken) == "minors", "a goalie still has room"
    assert pick({**roomy, "minors_goalie_spots": 0}, goalie, goalie_taken) == "minors", "no separate goalie cap means only the total applies"
