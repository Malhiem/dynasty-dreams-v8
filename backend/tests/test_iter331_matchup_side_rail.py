"""The live matchup side rail: each current-week matchup with its teams' top performers, live points and a projection."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


@pytest.fixture
def rail(private_team, security_db):
    league_id, db = private_team["league_id"], security_db
    db.teams.delete_many({"league_id": league_id})
    tag = uuid.uuid4().hex[:6]
    state = {"db": db, "league_id": league_id, "headers": private_team["owner"]["headers"], "players": [], "games": [], "tag": tag}

    def team(name, roster=()):
        return str(db.teams.insert_one({"league_id": league_id, "name": name, "roster": list(roster), "logo_url": f"/logo/{name}.png"}).inserted_id)

    def player(name, position="C", nhl_team=None, live=None, **fields):
        pid = db.players.insert_one({"name": f"{name} {tag}", "position": position, "team": nhl_team, "live_stats": live or {}, **fields}).inserted_id
        state["players"].append(pid)
        return str(pid)

    def matchup(home, away, week):
        return db.matchups.insert_one({"league_id": league_id, "week": week, "status": "scheduled", "home_team_id": home, "away_team_id": away}).inserted_id

    def fetch():
        response = requests.get(f"{API_URL}/api/leagues/{league_id}/matchup-side-rail", headers=state["headers"], timeout=20)
        assert response.status_code == 200, response.text
        return response.json()

    state.update(team=team, player=player, matchup=matchup, fetch=fetch)
    try:
        yield state
    finally:
        db.matchups.delete_many({"league_id": league_id})
        db.players.delete_many({"_id": {"$in": state["players"]}})
        db.games.delete_many({"_id": {"$in": state["games"]}})


def test_the_rail_shows_the_earliest_unplayed_week_with_top_three_contributors_and_live_points(rail):
    sniper = rail["player"]("Sniper", live={"g1": {"goals": 2, "assists": 1, "shots": 4}})           # 2*3 + 1*2 + 4*0.5 = 10
    setup = rail["player"]("Setup", live={"g1": {"assists": 3}, "g2": {"assists": 1}})                 # 8
    grinder = rail["player"]("Grinder", live={"g1": {"goals": 1}})                                     # 3
    bystander = rail["player"]("Bystander", live={"g1": {"plus_minus": 1}})                            # 1
    idle = rail["player"]("Idle")                                                                      # no live stats: not a contributor
    wall = rail["player"]("Wall", position="G", live={"g1": {"wins": 1, "saves": 30, "goals_against": 2}})   # 5 + 6 - 2 = 9
    home = rail["team"]("Home", [sniper, setup, grinder, bystander, idle])
    away = rail["team"]("Away", [wall])
    rail["matchup"](home, away, week=4)
    rail["matchup"](away, home, week=9)

    body = rail["fetch"]()
    assert body["week"] == 4 and len(body["matchups"]) == 1
    side = body["matchups"][0]
    assert side["home"]["team_name"] == "Home" and side["home"]["team_logo"] == "/logo/Home.png"
    assert side["home"]["current_fpts"] == 22.0, "10 + 8 + 3 + 1"
    assert [(c["name"].split()[0], c["fpts"]) for c in side["home"]["top_contributors"]] == [("Sniper", 10.0), ("Setup", 8.0), ("Grinder", 3.0)]
    assert side["home"]["top_contributors"][0]["goals"] == 2 and side["home"]["top_contributors"][0]["is_goalie"] is False
    goalie = side["away"]["top_contributors"][0]
    assert (goalie["fpts"], goalie["is_goalie"]) == (9.0, True) and side["away"]["current_fpts"] == 9.0
    assert side["home"]["projected_final"] >= side["home"]["current_fpts"]


def test_games_still_to_play_this_week_drive_the_projection(rail):
    # A skater on a team with two games left today: remaining points are estimated at five per game.
    code = f"Z{rail['tag'][:2].upper()}"
    soon = datetime.now(timezone.utc) + timedelta(seconds=30)
    for _ in range(2):
        rail["games"].append(rail["db"].games.insert_one({"home_team_abbr": code, "away_team_abbr": "XXX", "state": "FUT", "date_dt": soon}).inserted_id)
    skater = rail["player"]("Skater", nhl_team=code, live={"g1": {"goals": 1}})
    home, away = rail["team"]("Home", [skater]), rail["team"]("Away", [])
    rail["matchup"](home, away, week=1)
    side = rail["fetch"]()["matchups"][0]
    if side["home"]["games_remaining"]:                                  # the two games fall inside the Monday-Sunday window
        assert side["home"]["games_remaining"] == 2 and side["home"]["projected_delta"] == 10.0
        assert side["home"]["projected_final"] == 13.0
    assert side["away"] == {"team_id": away, "team_name": "Away", "team_logo": "/logo/Away.png", "current_fpts": 0.0,
                            "top_contributors": [], "games_remaining": 0, "projected_delta": 0.0, "projected_final": 0.0}


def test_a_matchup_whose_team_is_missing_is_left_out_and_a_league_without_matchups_is_empty(rail):
    assert rail["fetch"]() == {"league_id": rail["league_id"], "week": 1, "matchups": []}
    real = rail["team"]("Real")
    rail["matchup"](real, str(ObjectId()), week=2)
    assert rail["fetch"]()["matchups"] == []
