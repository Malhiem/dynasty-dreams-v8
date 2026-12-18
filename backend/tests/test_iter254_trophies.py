"""Trophies: runner-up and playoff MVP join the Trophy Room, and a league can switch any trophy off."""
import asyncio
import os
from datetime import datetime, timezone

import requests
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes.seasons import _build_season_trophies
from security_http_fixtures import security_db, security_users  # noqa: F401
from services.trophies import TROPHIES, is_enabled, playoff_mvp, valid_toggles


def team(tid, name, pf, **awards):
    return {"team_id": tid, "team_name": name, "points_for": pf, "awards": awards, "roster": [], "logo_url": None}


SNAPSHOT = {
    "season_year": 2026, "champion_team_name": "Champs",
    "teams": [team("t1", "Champs", 900, championship_won_at="x", division_winner_at="x"),
              team("t2", "Second", 800, runner_up_at="x"),
              team("t3", "Booby", 100, consolation_won_at="x")],
    "players": [], "playoff_mvp": {"player_id": "p9", "name": "Star", "position": "C", "team": "EDM",
                                   "points": 41.5, "owner_team_id": "t1", "owner_team_name": "Champs"},
}


def test_toggles_default_on_and_only_known_trophies_are_accepted():
    assert is_enabled(None, "champion") and is_enabled({}, "runner_up")
    assert not is_enabled({"trophies_enabled": {"runner_up": False}}, "runner_up")
    assert is_enabled({"trophies_enabled": {"runner_up": False}}, "champion")
    assert valid_toggles({"champion": True, "playoff_mvp": False})
    assert not valid_toggles({"made_up": True}) and not valid_toggles({"champion": "yes"}) and not valid_toggles(["champion"])
    assert {"champion", "runner_up", "consolation_winner", "season_mvp", "playoff_mvp"} <= set(TROPHIES)


def test_the_season_has_a_runner_up_consolation_winner_and_playoff_mvp():
    s = _build_season_trophies(SNAPSHOT)
    assert s["champion"]["team_name"] == "Champs"
    assert s["runner_up"]["team_name"] == "Second"
    assert s["consolation_winner"]["team_name"] == "Booby"
    assert (s["playoff_mvp"]["player_name"], s["playoff_mvp"]["points"], s["playoff_mvp"]["owner_team_name"]) == ("Star", 41.5, "Champs")


def test_a_switched_off_trophy_is_left_out_and_the_rest_stay():
    s = _build_season_trophies(SNAPSHOT, {"trophies_enabled": {"runner_up": False, "playoff_mvp": False, "division_winners": False}})
    assert s["runner_up"] is None and s["playoff_mvp"] is None and s["division_winners"] == []
    assert s["champion"] and s["consolation_winner"] and s["presidents_trophy"]


def run(fn):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(go())


def test_playoff_mvp_is_the_top_scorer_over_the_playoff_weeks_only():
    async def go(db):
        lid, a, b = ObjectId(), ObjectId(), ObjectId()
        league = {"_id": lid, "name": "t254", "season_start_date": "2026-11-09", "matchup_length_days": 7}
        week2 = [9540001, 9540002]            # Nov 17 and 18: in week 2 (Nov 16-22)
        week1 = 9540003                       # Nov 10: a regular-season game, must not count
        for gid, day in ((9540001, "2026-11-17"), (9540002, "2026-11-18"), (week1, "2026-11-10")):
            await db.games.insert_one({"nhl_game_id": gid, "date": day, "state": "OFF"})
        star = (await db.players.insert_one({"name": "Playoff Star", "position": "C", "team": "EDM", "player_type": "skater",
                                             "live_stats": {str(week1): {"goals": 9}, str(week2[0]): {"goals": 2}, str(week2[1]): {"assists": 1}}})).inserted_id
        depth = (await db.players.insert_one({"name": "Depth", "position": "C", "team": "TOR", "player_type": "skater",
                                              "live_stats": {str(week2[0]): {"assists": 1}}})).inserted_id
        for tid, pid in ((a, star), (b, depth)):
            await db.player_ownership_periods.insert_one({"team_id": str(tid), "league_id": str(lid), "player_id": str(pid),
                                                          "acquired_at": datetime(2026, 11, 1, tzinfo=timezone.utc), "released_at": None})
        await db.teams.insert_many([{"_id": a, "league_id": str(lid), "name": "A"}, {"_id": b, "league_id": str(lid), "name": "B"}])
        await db.matchups.insert_one({"league_id": str(lid), "week": 2, "is_playoff": True, "status": "completed",
                                      "home_team_id": str(a), "away_team_id": str(b)})
        try:
            card = await playoff_mvp(db, league)
            assert card["name"] == "Playoff Star" and card["owner_team_name"] == "A"
            assert card["points"] == 8.0          # 2 goals x 3 + 1 assist x 2; the Nov 10 hat-trick-plus is not a playoff game
            await db.matchups.delete_many({"league_id": str(lid)})
            assert await playoff_mvp(db, league) is None          # no playoffs played
        finally:
            await db.matchups.delete_many({"league_id": str(lid)})
            await db.teams.delete_many({"league_id": str(lid)})
            await db.player_ownership_periods.delete_many({"league_id": str(lid)})
            await db.players.delete_many({"_id": {"$in": [star, depth]}})
            await db.games.delete_many({"nhl_game_id": {"$in": [9540001, 9540002, week1]}})
    run(go)


def test_trophy_toggles_are_commissioner_only_and_hide_trophies_in_the_trophy_room(security_db, security_users):
    owner, stranger = security_users(), security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t254b", "commissioner_id": owner["id"], "season": "2026-27"})
    security_db.league_seasons.insert_one({"league_id": str(lid), **SNAPSHOT})
    try:
        base = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"
        url = f"{base}/leagues/{lid}"
        assert requests.put(url, json={"trophies_enabled": {"runner_up": False}}, headers=stranger["headers"]).status_code in (403, 404)
        for bad in ({"made_up": False}, {"runner_up": "no"}, ["runner_up"]):
            assert requests.put(url, json={"trophies_enabled": bad}, headers=owner["headers"]).status_code == 422
        room = requests.get(f"{base}/leagues/{lid}/trophy-room", headers=owner["headers"]).json()
        assert room["seasons"][0]["runner_up"]["team_name"] == "Second"
        r = requests.put(url, json={"trophies_enabled": {"runner_up": False, "playoff_mvp": False}}, headers=owner["headers"])
        assert r.status_code == 200 and r.json()["trophies_enabled"] == {"runner_up": False, "playoff_mvp": False}
        room = requests.get(f"{base}/leagues/{lid}/trophy-room", headers=owner["headers"]).json()
        season = room["seasons"][0]
        assert season["runner_up"] is None and season["playoff_mvp"] is None and season["champion"]
        assert not any(b["type"] == "runner_up" for tb in room["team_banners"] for b in tb["banners"])
        assert room["hall_of_fame"] == []                                  # the only player trophy was the playoff MVP
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.league_seasons.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})
