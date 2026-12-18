"""Closing a week in category, guillotine and all-play leagues, and re-seeding the first playoff round once the regular season ends."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from test_iter374_simulate_week_closing import add_team, matchup, simulate


def set_league(db, league, **fields):
    db.leagues.update_one({"_id": ObjectId(league)}, {"$set": fields})


def cleanup(db, league, *teams):
    db.matchups.delete_many({"league_id": league})
    db.teams.delete_many({"_id": {"$in": [ObjectId(t) for t in teams]}})


def test_a_category_league_week_records_category_results_and_a_tie_stays_a_tie_in_the_regular_season(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    set_league(security_db, league, scoring_format="h2h-categories")
    other = add_team(security_db, league, "Opponent")
    try:
        game = matchup(security_db, league, 2, private_team["id"], other)
        done = simulate(commissioner["headers"], league, 2)
        assert done.status_code == 200, done.text
        saved = security_db.matchups.find_one({"_id": ObjectId(game)})
        assert saved["status"] == "completed" and saved["winner"] is None and saved["decided_by_tiebreaker"] is False
        assert saved["home_score"] == 0 and saved["away_score"] == 0
        assert saved["home_categories_won"] == saved["away_categories_won"] == 0 and saved["categories_tied"] == len(saved["category_results"]) > 0
    finally:
        cleanup(security_db, league, other)


def test_a_tied_category_playoff_game_is_settled_by_the_regular_season_standings(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    set_league(security_db, league, scoring_format="h2h-categories")
    strong, weak = private_team["id"], add_team(security_db, league, "Weak")
    try:
        security_db.matchups.insert_one({"league_id": league, "week": 1, "status": "completed", "home_team_id": strong, "away_team_id": weak, "home_score": 9, "away_score": 1, "winner": strong, "is_playoff": False})
        game = matchup(security_db, league, 2, weak, strong, is_playoff=True)
        assert simulate(commissioner["headers"], league, 2).status_code == 200
        saved = security_db.matchups.find_one({"_id": ObjectId(game)})
        assert saved["status"] == "completed" and saved["winner"] == strong and saved["decided_by_tiebreaker"] is True
    finally:
        cleanup(security_db, league, weak)


def test_a_guillotine_week_eliminates_one_team_and_all_play_adds_no_phantom_records(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    one, two = private_team["id"], add_team(security_db, league, "Two")
    set_league(security_db, league, scoring_format="guillotine")
    try:
        matchup(security_db, league, 2, one, two)
        assert simulate(commissioner["headers"], league, 2).status_code == 200
        assert security_db.teams.count_documents({"league_id": league, "eliminated": True}) == 1, "exactly the lowest scorer is cut"
        security_db.matchups.update_many({"league_id": league}, {"$set": {"status": "scheduled"}})
        set_league(security_db, league, scoring_format="all_play")
        assert simulate(commissioner["headers"], league, 2).status_code == 200
        teams = list(security_db.teams.find({"league_id": league}))
        assert all(t["wins"] == 0 and t["losses"] == 0 for t in teams), "level scores give nobody an all-play win or loss"
    finally:
        cleanup(security_db, league, two)


def test_closing_the_last_regular_week_reseeds_the_unplayed_first_playoff_round_from_the_final_standings(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    leader, chaser = private_team["id"], add_team(security_db, league, "Chaser")
    set_league(security_db, league, scoring_format="head_to_head", playoffs_enabled=True, playoff_format="playoff_tree", playoff_teams=2,
               playoff_start_week=3, playoff_end_week=3, playoff_seeding_method="high_vs_low")
    security_db.teams.update_one({"_id": ObjectId(leader)}, {"$set": {"wins": 1, "points_for": 80}})
    security_db.teams.update_one({"_id": ObjectId(chaser)}, {"$set": {"losses": 1, "points_for": 20}})
    try:
        security_db.matchups.insert_one({"league_id": league, "week": 1, "status": "completed", "home_team_id": leader, "away_team_id": chaser, "home_score": 80, "away_score": 20, "winner": leader, "is_playoff": False})
        matchup(security_db, league, 2, leader, chaser)
        placeholder = matchup(security_db, league, 3, chaser, leader, is_playoff=True, bracket_round=1, is_consolation=False)
        assert simulate(commissioner["headers"], league, 2).status_code == 200
        seeded = security_db.matchups.find_one({"_id": ObjectId(placeholder)})
        assert (seeded["home_team_id"], seeded["away_team_id"]) == (leader, chaser), "the better seed hosts the first-round game"
        assert seeded["status"] == "scheduled"
    finally:
        cleanup(security_db, league, chaser)
