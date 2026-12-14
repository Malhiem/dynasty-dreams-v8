"""Matchup stars: starring a game, the auto-watch reasons, and the head-to-head line shown on each matchup."""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

SEASON = "2025-26"


def _api(method, path, headers=None, **kwargs):
    return getattr(requests, method)(f"{API_URL}/api{path}", headers=headers or {}, timeout=20, **kwargs)


@pytest.fixture
def season(private_team, security_db):
    """Six teams, eight finished games, three upcoming games in week 9 of a 10-week season with 2 playoff spots.

    Wins:  A 3, B 2, C 2, D 1, E 0, F 0 (so ranks A B C D E F).  Divisions: East = A, E, F; West = B, C, D.
    Conferences: one = A, B; two = C, D, E, F.  Upcoming: B v C, E v F, A v D.
    """
    league_id = private_team["league_id"]
    security_db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"playoff_teams": 2, "regular_season_weeks": 10}})
    names = {"A": private_team["id"]}
    layout = {"A": ("East", "one"), "B": ("West", "one"), "C": ("West", "two"),
              "D": ("West", "two"), "E": ("East", "two"), "F": ("East", "two")}
    for letter in "BCDEF":
        names[letter] = str(security_db.teams.insert_one({"league_id": league_id, "name": f"Team {letter}", "roster": []}).inserted_id)
    for letter, (division, conference) in layout.items():
        security_db.teams.update_one({"_id": ObjectId(names[letter])}, {"$set": {"division_id": division, "conference_id": conference}})

    def game(week, home, away, status="completed", winner=None, season=SEASON):
        row = {"league_id": league_id, "week": week, "season": season, "status": status,
               "home_team_id": names[home] if home in names else home, "away_team_id": names[away] if away in names else away}
        if winner:
            row["winner_team_id"] = names[winner]
        return str(security_db.matchups.insert_one(row).inserted_id)

    for week, home, away, winner in ((1, "A", "C", "A"), (1, "B", "E", "B"), (2, "A", "D", "A"), (2, "B", "F", "B"),
                                     (3, "A", "E", "A"), (3, "C", "D", "C"), (4, "C", "F", "C"), (4, "D", "E", "D")):
        game(week, home, away, winner=winner)
    game(5, "A", "D")  # a finished game with no winner: counts for nothing in the head-to-head
    upcoming = {"B-C": game(9, "B", "C", "scheduled"), "E-F": game(9, "E", "F", "scheduled"), "A-D": game(9, "A", "D", "scheduled")}
    try:
        yield {**private_team, "teams": names, "upcoming": upcoming, "game": game}
    finally:
        security_db.matchups.delete_many({"league_id": league_id})
        security_db.matchup_stars.delete_many({"league_id": league_id})


def test_starring_a_matchup_toggles_it_and_lists_it_for_that_user_only(season, security_users):
    owner = season["owner"]["headers"]
    matchup_id = season["upcoming"]["B-C"]
    assert _api("post", f"/matchup-stars/{matchup_id}").status_code == 401
    assert _api("post", "/matchup-stars/not-an-id", owner).status_code == 400
    assert _api("post", f"/matchup-stars/{ObjectId()}", owner).status_code == 404

    assert _api("post", f"/matchup-stars/{matchup_id}", owner).json() == {"matchup_id": matchup_id, "starred": True}
    listing = _api("get", "/matchup-stars", owner, params={"league_id": season["league_id"]}).json()
    assert listing["starred_ids"] == [matchup_id]

    other = security_users()
    assert _api("get", "/matchup-stars", other["headers"], params={"league_id": season["league_id"]}).status_code in (403, 404)

    assert _api("post", f"/matchup-stars/{matchup_id}", owner).json() == {"matchup_id": matchup_id, "starred": False}
    assert _api("get", "/matchup-stars", owner, params={"league_id": season["league_id"]}).json()["starred_ids"] == []


def test_the_list_defaults_to_the_next_scheduled_week_and_explains_why_each_game_is_worth_watching(season):
    body = _api("get", "/matchup-stars", season["owner"]["headers"], params={"league_id": season["league_id"]}).json()
    assert body["week"] == 9
    watch = body["auto_watch"]
    assert watch[season["upcoming"]["B-C"]] == ["rivalry", "standings_battle", "rank_jump", "conference_lead", "playoff_implications"]
    assert watch[season["upcoming"]["E-F"]] == ["rivalry", "rank_jump", "last_place_battle"]
    assert watch[season["upcoming"]["A-D"]] == ["division_lead", "conference_lead", "playoff_clinch"]


def test_the_head_to_head_line_counts_wins_for_each_side_and_skips_games_with_no_winner(season):
    h2h = _api("get", "/matchup-stars", season["owner"]["headers"], params={"league_id": season["league_id"]}).json()["h2h"]
    a, d = season["teams"]["A"], season["upcoming"]["A-D"]
    assert h2h[d] == {"last_season": "1-0", "all_time": "1-0", "streak_wins": 1, "streak_team_id": a, "perspective_team_id": a}
    never_met = h2h[season["upcoming"]["B-C"]]
    assert never_met["all_time"] == "0-0" and never_met["streak_wins"] == 0 and never_met["streak_team_id"] is None


def test_a_streak_ends_at_the_first_game_the_other_side_won(season, security_db):
    a, d = season["teams"]["A"], season["teams"]["D"]
    season["game"](6, "D", "A", winner="D", season="2026-27")      # newest meeting: D wins
    season["game"](7, "D", "A", winner="D", season="2026-27")
    body = _api("get", "/matchup-stars", season["owner"]["headers"], params={"league_id": season["league_id"]}).json()
    line = body["h2h"][season["upcoming"]["A-D"]]
    assert line["streak_team_id"] == d and line["streak_wins"] == 2, "two D wins in a row, then A's earlier win breaks it"
    assert line["all_time"] == "1-2" and line["last_season"] == "0-2", "the newest season in the data counts as the current one"
    assert a != d


def test_a_week_can_be_asked_for_and_an_empty_week_has_no_suggestions(season):
    headers, params = season["owner"]["headers"], {"league_id": season["league_id"]}
    week_one = _api("get", "/matchup-stars", headers, params={**params, "week": 1}).json()
    assert week_one["week"] == 1 and len(week_one["h2h"]) == 2
    empty = _api("get", "/matchup-stars", headers, params={**params, "week": 20}).json()
    assert empty["auto_watch"] == {} and empty["h2h"] == {}


def test_games_with_a_missing_or_unknown_team_are_left_out_of_the_suggestions(season, security_db):
    ghost = str(ObjectId())
    broken = season["game"](9, ghost, season["teams"]["A"], "scheduled")           # a team that no longer exists
    half = str(security_db.matchups.insert_one({"league_id": season["league_id"], "week": 9, "status": "scheduled",
                                                "home_team_id": season["teams"]["B"]}).inserted_id)   # no away team
    body = _api("get", "/matchup-stars", season["owner"]["headers"], params={"league_id": season["league_id"]}).json()
    assert broken not in body["auto_watch"] and half not in body["auto_watch"]
    assert half not in body["h2h"], "a game with no second team has no head-to-head line"
    assert body["auto_watch"][season["upcoming"]["A-D"]], "the other games are unaffected"


def test_a_league_with_no_scheduled_games_returns_no_week(season, security_db):
    security_db.matchups.update_many({"league_id": season["league_id"]}, {"$set": {"status": "completed"}})
    body = _api("get", "/matchup-stars", season["owner"]["headers"], params={"league_id": season["league_id"]}).json()
    assert body["week"] is None and body["auto_watch"] == {} and body["h2h"] == {}
