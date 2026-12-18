"""Standings order: wins, wins against the tied teams, points, points against the tied teams.
Winner crown: wins, wins inside the division or conference, points."""
from services.standings_rank import DEFAULT_CATEGORY_TIEBREAKERS, DEFAULT_TIEBREAKERS, head_to_head, rank_teams, tiebreaker_order


def team(name, wins, pf=0.0):
    return {"_id": name, "wins": wins, "points_for": pf}


def game(home, away, hs, as_, winner="auto", **extra):
    return {"status": "completed", "home_team_id": home, "away_team_id": away, "home_score": hs, "away_score": as_,
            "winner": home if hs > as_ else away if as_ > hs else None, **extra} if winner == "auto" else \
           {"status": "completed", "home_team_id": home, "away_team_id": away, "home_score": hs, "away_score": as_, "winner": winner, **extra}


def order(teams, matchups=()):
    return [t["_id"] for t in rank_teams(teams, head_to_head(matchups))]


def test_most_wins_comes_first():
    assert order([team("a", 3, 900), team("b", 5, 100)]) == ["b", "a"]


def test_tied_on_wins_the_head_to_head_beats_more_points():
    teams = [team("a", 5, 900), team("b", 5, 700)]
    assert order(teams) == ["a", "b"]                                    # no results between them: points decide
    assert order(teams, [game("b", "a", 100, 90)]) == ["b", "a"]         # b beat a


def test_three_way_tie_counts_wins_only_against_the_tied_teams():
    teams = [team("a", 5, 500), team("b", 5, 600), team("c", 5, 700), team("z", 2, 0)]
    games = [game("a", "z", 100, 50), game("a", "z", 100, 50), game("a", "z", 100, 50),   # wins over a team outside the tie
             game("b", "c", 100, 90)]                                                      # b beat c
    assert order(teams, games) == ["b", "c", "a", "z"]                # b: 1 win vs the tied; c and a: 0, c has more points; z has fewer wins


def test_points_decide_before_points_against_the_tied_teams():
    games = [game("a", "b", 100, 60), game("b", "a", 130, 70)]          # one win each; b scored 190 against a, a 170
    assert order([team("a", 4, 800), team("b", 4, 700)], games) == ["a", "b"]    # overall points come first
    assert order([team("a", 4, 700), team("b", 4, 700)], games) == ["b", "a"]    # level on points: points against a decide


def test_exactly_level_teams_keep_a_stable_order():
    assert order([team("b", 1, 10), team("a", 1, 10)]) == ["a", "b"]


def test_head_to_head_ignores_playoffs_open_games_and_uses_the_score_when_no_winner():
    h2h = head_to_head([
        game("a", "b", 100, 90),
        game("a", "b", 100, 90, is_playoff=True),
        {"status": "scheduled", "home_team_id": "a", "away_team_id": "b", "home_score": 0, "away_score": 0},
        {"status": "completed", "home_team_id": "b", "away_team_id": "a", "home_score": 60, "away_score": 80},   # no winner field
    ])
    assert h2h["a"]["b"] == {"wins": 2, "points": 180.0, "cat_wins": 0}
    assert h2h["b"]["a"] == {"wins": 0, "points": 150.0, "cat_wins": 0}


def test_division_leader_is_first_among_the_division_by_the_same_rule():
    division = [team("a", 9, 900), team("b", 9, 800), team("c", 3, 0)]       # a and b tied; b swept a
    games = [game("b", "a", 100, 90), game("a", "b", 80, 95)]
    assert order(division, games)[0] == "b"                                  # the crown goes to b, as the table shows


# ── league managers choose the order ─────────────────────────────────────────
def league(*rules):
    return {"standings_tiebreakers": list(rules)}


def test_the_default_order_applies_when_a_league_has_none_or_a_stale_one():
    assert tiebreaker_order(None) == DEFAULT_TIEBREAKERS
    assert tiebreaker_order({}) == DEFAULT_TIEBREAKERS
    assert tiebreaker_order(league("nonsense")) == DEFAULT_TIEBREAKERS
    assert tiebreaker_order(league("points_for", "points_for")) == DEFAULT_TIEBREAKERS


def test_points_first_puts_the_higher_scorer_ahead_of_the_head_to_head_winner():
    teams = [team("a", 5, 900), team("b", 5, 700)]
    games = [game("b", "a", 100, 90)]                                    # b beat a
    assert [t["_id"] for t in rank_teams(teams, head_to_head(games), league("points_for", "head_to_head_wins"))] == ["a", "b"]
    assert [t["_id"] for t in rank_teams(teams, head_to_head(games), league("head_to_head_wins", "points_for"))] == ["b", "a"]


def test_a_rule_left_out_is_not_used():
    teams = [team("a", 5, 900), team("b", 5, 700)]
    games = [game("b", "a", 100, 90)]
    assert [t["_id"] for t in rank_teams(teams, head_to_head(games), league("points_for"))] == ["a", "b"]
    assert [t["_id"] for t in rank_teams(teams, head_to_head(games), league())] == ["a", "b"]      # only the team id is left


def test_division_and_conference_wins_count_all_games_inside_the_group():
    teams = [dict(team("a", 5, 100), division="East", conference="X"), dict(team("b", 5, 900), division="East", conference="X"),
             dict(team("c", 1, 0), division="East", conference="X"), dict(team("d", 1, 0), division="West", conference="X"),
             dict(team("e", 1, 0), division="North", conference="Y")]
    games = [game("a", "c", 100, 50), game("a", "c", 100, 50),            # two wins inside the division
             game("b", "d", 100, 50), game("b", "d", 100, 50), game("b", "e", 100, 50)]
    h2h = head_to_head(games)
    assert [t["_id"] for t in rank_teams(teams, h2h, league("division_wins", "points_for"))][:2] == ["a", "b"]
    assert [t["_id"] for t in rank_teams(teams, h2h, league("conference_wins", "points_for"))][:2] == ["b", "a"]   # b: 2 vs d in X; a: 2 vs c


def test_group_wins_use_the_whole_league_when_only_some_teams_are_ranked():
    pair = [dict(team("a", 5, 100), division="East"), dict(team("b", 5, 900), division="East")]
    third = dict(team("z", 0, 0), division="East")                        # a division mate who is not being ranked here
    h2h = head_to_head([game("a", "z", 100, 50)])
    rules = league("division_wins", "points_for")
    assert [t["_id"] for t in rank_teams(pair, h2h, rules)] == ["b", "a"]                          # z unknown: no division win
    assert [t["_id"] for t in rank_teams(pair, h2h, rules, universe=pair + [third])] == ["a", "b"]


# ── category leagues: matchups are decided by categories won ─────────────────
CATS = {"scoring_format": "h2h-categories"}


def cat_game(home, away, hcats, acats):
    return {"status": "completed", "home_team_id": home, "away_team_id": away, "home_score": hcats, "away_score": acats,
            "winner": home if hcats > acats else away if acats > hcats else None,
            "home_categories_won": hcats, "away_categories_won": acats}


def cat_order(teams, games, *rules, **league_extra):
    lg = {**CATS, **({"standings_tiebreakers": list(rules)} if rules else {}), **league_extra}
    return [t["_id"] for t in rank_teams(teams, head_to_head(games), lg)]


def test_category_leagues_default_to_category_rules_and_ignore_points_rules():
    assert tiebreaker_order(CATS) == DEFAULT_CATEGORY_TIEBREAKERS
    assert tiebreaker_order({**CATS, "standings_tiebreakers": ["head_to_head_wins"]}) == DEFAULT_CATEGORY_TIEBREAKERS
    assert tiebreaker_order({"standings_tiebreakers": ["category_wins"]}) == DEFAULT_TIEBREAKERS    # not a category league


def test_most_categories_won_comes_before_head_to_head_and_points():
    teams = [team("a", 4, 900), team("b", 4, 100), team("z", 0, 0)]
    games = [cat_game("a", "z", 5, 4), cat_game("b", "z", 9, 0), cat_game("a", "b", 5, 4)]   # a beat b but won fewer categories overall
    assert cat_order(teams, games) == ["b", "a", "z"]                                          # b: 9+4=13; a: 5+5=10


def test_categories_won_against_the_tied_teams_decide_next():
    teams = [team("a", 3, 100), team("b", 3, 900), team("z", 0, 0)]
    games = [cat_game("a", "z", 6, 3), cat_game("b", "z", 6, 3),            # level on categories won overall
             cat_game("a", "b", 4, 5), cat_game("b", "a", 5, 4)]            # ...and 8-10 against each other
    assert cat_order(teams, games) == ["b", "a", "z"]                       # b has 10 in the head-to-head
    assert cat_order(teams, games, "points_for") == ["b", "a", "z"]
    assert cat_order(teams, games, "category_wins", "points_for") == ["b", "a", "z"]


def test_division_and_conference_category_wins_count_the_whole_group():
    teams = [dict(team("a", 2, 100), division="East", conference="X"), dict(team("b", 2, 900), division="West", conference="X"),
             dict(team("c", 0, 0), division="East", conference="X"), dict(team("d", 0, 0), division="West", conference="Y")]
    games = [cat_game("a", "c", 5, 5), cat_game("b", "d", 5, 5)]                     # level overall
    assert cat_order(teams, games, "division_category_wins", "points_for")[:2] == ["b", "a"]   # b: 5 vs d in West? d is West: yes; a: 5 vs c in East: equal -> points
    games2 = [cat_game("a", "c", 8, 2), cat_game("b", "d", 5, 5), cat_game("b", "c", 3, 7)]   # a: 8, b: 8 overall
    assert cat_order(teams, games2, "conference_category_wins", "points_for")[:2] == ["a", "b"]  # a: 8 in X; b: 3 vs c in X, 5 vs d in Y


# ── the setting, over HTTP ───────────────────────────────────────────────────
import os
from bson import ObjectId
import requests
from security_http_fixtures import security_db, security_users  # noqa: F401


def test_only_the_commissioner_can_set_valid_tiebreakers(security_db, security_users):
    owner, stranger = security_users(), security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t253", "commissioner_id": owner["id"], "season": "2026-27"})
    try:
        url = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api/leagues/{lid}"
        order = ["points_for", "division_wins"]
        assert requests.put(url, json={"standings_tiebreakers": order}, headers=stranger["headers"]).status_code in (403, 404)
        for bad in (["points_for", "points_for"], ["coin_flip"], "points_for"):
            assert requests.put(url, json={"standings_tiebreakers": bad}, headers=owner["headers"]).status_code == 422
        r = requests.put(url, json={"standings_tiebreakers": order}, headers=owner["headers"])
        assert r.status_code == 200 and r.json()["standings_tiebreakers"] == order
        assert security_db.leagues.find_one({"_id": lid})["standings_tiebreakers"] == order
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.audit_log.delete_many({"league_id": str(lid)})
