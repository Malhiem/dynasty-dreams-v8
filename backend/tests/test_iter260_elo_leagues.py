"""ELO: leagues can opt out, private leagues stay private, ratings carry between leagues, tiers need a real sample."""
import os

import pytest
import requests
from bson import ObjectId

from routes import ratings as ratings_routes
from routes.ratings import (K_FACTOR, MIN_MATCHUPS_FOR_TIER, PROVISIONAL_K, START_RATING, UNRANKED, apply_matchup_elo,
                            entry_rating, k_for, league_is_rated, placement, update_pair)
from router_test_utils import isolated_router_app
from security_http_fixtures import security_db, security_users  # noqa: F401

BASE = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"


def test_rating_rules():
    assert league_is_rated({"name": "x"}) and league_is_rated({"elo_enabled": True})
    assert not league_is_rated({"elo_enabled": False}) and not league_is_rated({"is_test_sandbox": True}) and not league_is_rated(None)
    assert k_for(0, 50) == PROVISIONAL_K and k_for(9, 9) == PROVISIONAL_K and k_for(10, 40) == K_FACTOR
    new_a, new_b, _ = update_pair(1500, 1700, 1.0, PROVISIONAL_K)
    assert round((new_a - 1500) + (new_b - 1700), 9) == 0                         # still zero-sum at the higher K
    assert entry_rating([]) == START_RATING
    one = {"rating": 1800, "rating_history": [{}] * 10}
    assert entry_rating([one]) == 1650                                            # 10 of 20 matchups: halfway to the owner's 1800
    assert entry_rating([{"rating": 1800, "rating_history": [{}] * 20}]) == 1800
    assert entry_rating([{"rating": 1300, "rating_history": [{}] * 40}]) == 1300
    assert placement(1700, MIN_MATCHUPS_FOR_TIER - 1, [1400, 1500, 1600]) == (None, UNRANKED)
    assert placement(1700, MIN_MATCHUPS_FOR_TIER, [1400, 1500, 1600])[0] > 90


async def played(db, league_id, home, away):
    mid = (await db.matchups.insert_one({"league_id": league_id, "home_team_id": home, "away_team_id": away,
                                         "winner": home, "status": "completed", "week": 1})).inserted_id
    return await apply_matchup_elo(league_id, await db.matchups.find_one({"_id": mid}))


@pytest.mark.asyncio
async def test_opted_out_and_sandbox_leagues_are_not_rated():
    async with isolated_router_app(ratings_routes) as ctx:
        for flags in ({"elo_enabled": False}, {"is_test_sandbox": True}):
            lid = str((await ctx.db.leagues.insert_one({"name": "L", **flags})).inserted_id)
            a, b = [str((await ctx.db.teams.insert_one({"league_id": lid, "name": n, "owner_id": n})).inserted_id) for n in "ab"]
            assert await played(ctx.db, lid, a, b) is None
            assert "rating" not in await ctx.db.teams.find_one({"_id": ObjectId(a)})


@pytest.mark.asyncio
async def test_a_new_team_starts_from_its_owners_rating_and_leagues_reflect_who_plays_in_them():
    async with isolated_router_app(ratings_routes) as ctx:
        db = ctx.db
        strong = str((await db.leagues.insert_one({"name": "Strong"})).inserted_id)
        # the owner "vet" has 30 rated matchups at 1800 in another league
        await db.teams.insert_one({"league_id": str((await db.leagues.insert_one({"name": "Old"})).inserted_id), "name": "Vet old",
                                   "owner_id": "vet", "rating": 1800, "rating_history": [{"rating_after": 1800}] * 30})
        vet = str((await db.teams.insert_one({"league_id": strong, "name": "Vet", "owner_id": "vet"})).inserted_id)
        rookie = str((await db.teams.insert_one({"league_id": strong, "name": "Rookie", "owner_id": "new"})).inserted_id)
        out = await played(db, strong, vet, rookie)
        assert out["home_before"] == 1800 and out["away_before"] == START_RATING
        # beating a stronger team is worth more than a flat 1500 vs 1500 win (the rookie lost 32 at most, K 48 -> up to 48)
        assert 0 < out["delta"] < PROVISIONAL_K
        flat = update_pair(1500, 1500, 1.0, PROVISIONAL_K)[2]
        assert out["delta"] < flat                                                  # the favourite gains less for the win
        history = (await db.teams.find_one({"_id": ObjectId(vet)}))["rating_history"][0]
        assert history["k"] == PROVISIONAL_K and history["rating_before"] == 1800


@pytest.mark.asyncio
async def test_opted_out_results_do_not_count_toward_user_ratings_and_private_leagues_stay_private():
    async with isolated_router_app(ratings_routes) as ctx:
        db = ctx.db
        user = (await db.users.insert_one({"name": "U", "username": "u260", "email": "u260@e.com"})).inserted_id
        uid = str(user)
        leagues = {}
        for name, flags in (("public", {"is_private": False}), ("private", {"is_private": True}), ("out", {"elo_enabled": False})):
            lid = str((await db.leagues.insert_one({"name": name, **flags})).inserted_id)
            leagues[name] = lid
            await db.teams.insert_one({"league_id": lid, "name": f"T {name}", "owner_id": uid, "rating": 1600 if name != "out" else 2000,
                                       "rating_history": [{"rating_after": 1600 if name != "out" else 2000}] * 6})
        # the opted-out league's 2000s are not in the number; the private league is, but unnamed to other viewers
        body = (await ctx.client.get(f"/api/users/{uid}/rating")).json()
        assert body["rating"] == 1600.0 and body["samples"] == 12 and body["matchups_rated"] == 12
        assert [t["team_name"] for t in body["teams"]] == ["T public"] and body["teams_count"] == 1
        assert not any(leagues["private"] in str(v) for v in body["teams"])
        # a team in the private league is not visible to an outsider; one in the opted-out league is not rated at all
        t_private = str((await db.teams.find_one({"league_id": leagues["private"]}))["_id"])
        t_out = str((await db.teams.find_one({"league_id": leagues["out"]}))["_id"])
        assert (await ctx.client.get(f"/api/teams/{t_private}/rating")).status_code == 404
        assert (await ctx.client.get(f"/api/teams/{t_out}/rating")).status_code == 404


@pytest.mark.asyncio
async def test_league_rating_is_for_members_and_says_when_a_league_opted_out():
    async with isolated_router_app(ratings_routes) as ctx:      # the fake signed-in user is test_user_0001
        mine = str((await ctx.db.leagues.insert_one({"name": "Mine", "commissioner_id": "test_user_0001", "elo_enabled": False})).inserted_id)
        other = str((await ctx.db.leagues.insert_one({"name": "Other", "commissioner_id": "someone-else"})).inserted_id)
        body = (await ctx.client.get(f"/api/leagues/{mine}/rating")).json()
        assert body["enabled"] is False and "team_ratings" not in body
        assert (await ctx.client.get(f"/api/leagues/{other}/rating")).status_code == 403


@pytest.mark.asyncio
async def test_a_league_without_enough_matchups_or_teams_is_unranked():
    async with isolated_router_app(ratings_routes) as ctx:
        ratings_routes._percentile_cache["at"] = None
        lid = str((await ctx.db.leagues.insert_one({"name": "Small", "commissioner_id": "test_user_0001"})).inserted_id)
        a, b = [str((await ctx.db.teams.insert_one({"league_id": lid, "name": n, "owner_id": n})).inserted_id) for n in "ab"]
        await played(ctx.db, lid, a, b)
        body = (await ctx.client.get(f"/api/leagues/{lid}/rating")).json()
        assert body["tier"] == UNRANKED and body["percentile"] is None
        team = (await ctx.client.get(f"/api/teams/{a}/rating")).json()
        assert team["tier"] == UNRANKED and team["provisional"] is True and team["matchups_rated"] == 1


def test_a_commissioner_can_opt_the_league_out_and_back_in(security_db, security_users):
    owner, other = security_users(), security_users()
    made = requests.post(f"{BASE}/leagues", headers=owner["headers"], json={
        "name": "t260", "format": "redraft", "scoring_format": "head_to_head", "max_teams": 4, "is_private": False})
    assert made.status_code == 200, made.text
    lid = made.json()["id"]
    try:
        assert requests.get(f"{BASE}/leagues/{lid}", headers=owner["headers"]).json()["elo_enabled"] is True      # on by default
        assert requests.put(f"{BASE}/leagues/{lid}", json={"elo_enabled": False}, headers=other["headers"]).status_code == 403
        r = requests.put(f"{BASE}/leagues/{lid}", json={"elo_enabled": False}, headers=owner["headers"])
        assert r.status_code == 200 and r.json()["elo_enabled"] is False
        assert requests.get(f"{BASE}/leagues/{lid}", headers=owner["headers"]).json()["elo_enabled"] is False
        # the change is in the 30-day settings history, so support can undo it
        assert security_db.league_settings_history.find_one({"league_id": lid, "changes.elo_enabled.to": False})
        assert requests.put(f"{BASE}/leagues/{lid}", json={"elo_enabled": True}, headers=owner["headers"]).json()["elo_enabled"] is True
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(lid)})
        security_db.teams.delete_many({"league_id": lid})
        security_db.league_settings_history.delete_many({"league_id": lid})
