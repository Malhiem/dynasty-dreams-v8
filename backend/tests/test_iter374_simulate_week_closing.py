"""Closing a matchup week as commissioner: who may do it, when it is refused, tied playoff games settled by the league's tiebreakers, and winners moving up the bracket."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def simulate(headers, league, week):
    return requests.post(f"{API_URL}/api/matchups/simulate-week", headers=headers, json={"league_id": league, "week": week}, timeout=60)


def add_team(db, league, name, owner_id=None):
    return str(db.teams.insert_one({"league_id": league, "name": name, "owner_id": owner_id or str(ObjectId()), "roster": [], "lineup": {}, "wins": 0, "losses": 0, "ties": 0,
                                    "points_for": 0, "points_against": 0}).inserted_id)


def matchup(db, league, week, home, away, **fields):
    return str(db.matchups.insert_one({"league_id": league, "week": week, "status": "scheduled", "home_team_id": home, "away_team_id": away, "home_team_name": "Home", "away_team_name": "Away", "home_score": 0, "away_score": 0, **fields}).inserted_id)


def test_only_the_commissioner_can_close_a_week_and_only_when_there_is_something_ready_to_close(private_team, security_users, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    other = add_team(security_db, league, "Other")
    try:
        assert simulate(commissioner["headers"], str(ObjectId()), 1).status_code == 404
        assert simulate(security_users()["headers"], league, 1).status_code == 403
        empty = simulate(commissioner["headers"], league, 7)
        assert empty.status_code == 400 and "No scheduled matchups" in empty.json()["detail"]
        matchup(security_db, league, 1, private_team["id"], "")
        open_slot = simulate(commissioner["headers"], league, 1)
        assert open_slot.status_code == 400 and "open schedule slots" in open_slot.json()["detail"]
        security_db.matchups.delete_many({"league_id": league})
        matchup(security_db, league, 2, private_team["id"], other)
        security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"season_start_date": "2999-01-01"}})
        early = simulate(commissioner["headers"], league, 2)
        assert early.status_code == 409 and "Week is not ready to close" in early.json()["detail"]
        assert security_db.matchups.find_one({"league_id": league})["status"] == "scheduled"
    finally:
        security_db.matchups.delete_many({"league_id": league})
        security_db.teams.delete_one({"_id": ObjectId(other)})


def test_a_tied_playoff_game_goes_to_the_team_that_ranked_higher_in_the_regular_season(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    strong, weak = private_team["id"], add_team(security_db, league, "Weak")
    try:
        security_db.matchups.insert_one({"league_id": league, "week": 1, "status": "completed", "home_team_id": strong, "away_team_id": weak, "home_score": 90, "away_score": 40, "winner": strong, "is_playoff": False})
        game = matchup(security_db, league, 2, weak, strong, is_playoff=True)
        regular = matchup(security_db, league, 2, strong, weak)
        body = simulate(commissioner["headers"], league, 2)
        assert body.status_code == 200, body.text
        playoff, season = security_db.matchups.find_one({"_id": ObjectId(game)}), security_db.matchups.find_one({"_id": ObjectId(regular)})
        assert (playoff["home_score"], playoff["away_score"]) == (0, 0) and playoff["status"] == "completed"
        assert playoff["winner"] == strong and playoff["decided_by_tiebreaker"] is True, "the regular-season leader advances"
        assert season["winner"] is None and season["status"] == "completed", "a tied regular-season game stays a tie"
        assert "simulated_at" in playoff
    finally:
        security_db.matchups.delete_many({"league_id": league})
        security_db.teams.delete_one({"_id": ObjectId(weak)})


def test_playoff_winners_move_into_the_open_slot_of_the_next_round(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    a, b, c, d = private_team["id"], add_team(security_db, league, "Bee"), add_team(security_db, league, "Sea"), add_team(security_db, league, "Dee")
    try:
        security_db.matchups.insert_many([
            {"league_id": league, "week": 1, "status": "completed", "home_team_id": a, "away_team_id": b, "home_score": 5, "away_score": 1, "winner": a, "is_playoff": False},
            {"league_id": league, "week": 1, "status": "completed", "home_team_id": c, "away_team_id": d, "home_score": 5, "away_score": 1, "winner": c, "is_playoff": False},
        ])
        first = matchup(security_db, league, 2, a, b, is_playoff=True, bracket_round=1)
        second = matchup(security_db, league, 2, c, d, is_playoff=True, bracket_round=1)
        final = matchup(security_db, league, 3, "", "", is_playoff=True, bracket_round=2, status="pending", home_team_tbd=True, away_team_tbd=True)
        assert simulate(commissioner["headers"], league, 2).status_code == 200
        advanced = security_db.matchups.find_one({"_id": ObjectId(final)})
        assert advanced["home_team_id"] == a and advanced["home_team_name"] == "Security fixture team" and advanced["home_team_tbd"] is False
        assert advanced["away_team_id"] == c and advanced["away_team_name"] == "Sea" and advanced["away_team_tbd"] is False
        assert security_db.matchups.find_one({"_id": ObjectId(first)})["winner"] == a and security_db.matchups.find_one({"_id": ObjectId(second)})["winner"] == c
    finally:
        security_db.matchups.delete_many({"league_id": league})
        security_db.teams.delete_many({"_id": {"$in": [ObjectId(x) for x in (b, c, d)]}})
