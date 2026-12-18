"""Playoff games have their own record; category leagues score recorded stat points 1:1."""
import requests

from services.season_record import count_result, separate_playoff_results
from test_iter251_closed_week_rescoring import (  # noqa: F401
    World, _base, cat_world, rescore, run, scores, security_db, security_users, world)


def regular(w, tid):
    t = w.team(tid)
    return t["wins"], t["losses"], t["points_for"], t["points_against"]


def test_a_playoff_game_never_touches_the_regular_season_record(security_db):
    w = World(security_db, playoff=True)
    try:
        before = (regular(w, w.home), regular(w, w.away))
        m = security_db.matchups.find_one({"_id": w.mid})
        run(lambda db: count_result(db, m, 100.0, 90.0, str(w.home)))
        assert (regular(w, w.home), regular(w, w.away)) == before
        h, a = w.team(w.home), w.team(w.away)
        assert (h["playoff_wins"], h["playoff_points_for"], h["playoff_points_against"]) == (1, 100.0, 90.0)
        assert (a["playoff_losses"], a["playoff_points_for"]) == (1, 90.0)
        assert "playoff_wins" not in a or a["playoff_wins"] == 0
    finally:
        w.cleanup()


def test_a_regular_game_still_counts_in_the_season_record(security_db):
    w = World(security_db)
    try:
        m = security_db.matchups.find_one({"_id": w.mid})
        run(lambda db: count_result(db, m, 100.0, 90.0, str(w.home)))
        assert regular(w, w.home) == (6, 2, 800.0, 740.0)
        assert "playoff_wins" not in w.team(w.home)
    finally:
        w.cleanup()


def test_a_playoff_flip_moves_the_playoff_record_only(security_db, scores):
    w = World(security_db, playoff=True)
    try:
        run(lambda db: separate_playoff_results(db, str(w.lid)))          # the 100-90 result, as stored
        before = (regular(w, w.home), regular(w, w.away))
        scores.update({str(w.home): 70.0, str(w.away): 95.0})
        assert rescore(w)["result_changed"]
        assert (regular(w, w.home), regular(w, w.away)) == before
        h, a = w.team(w.home), w.team(w.away)
        assert (h["playoff_wins"], h["playoff_losses"], h["playoff_points_for"]) == (0, 1, 70.0)
        assert (a["playoff_wins"], a["playoff_points_for"]) == (1, 95.0)
    finally:
        w.cleanup()


def test_old_leagues_have_their_playoff_games_taken_out_of_the_season_record_once(security_db):
    w = World(security_db, playoff=True)          # the 100-90 playoff win is inside Home's 5-2, 700-650
    try:
        assert run(lambda db: separate_playoff_results(db, str(w.lid))) == 1
        assert regular(w, w.home) == (4, 2, 600.0, 560.0)
        assert regular(w, w.away) == (2, 4, 610.0, 550.0)
        assert w.team(w.home)["playoff_wins"] == 1
        assert run(lambda db: separate_playoff_results(db, str(w.lid))) == 0      # idempotent
        assert regular(w, w.home) == (4, 2, 600.0, 560.0) and w.team(w.home)["playoff_wins"] == 1
    finally:
        w.cleanup()


def test_category_matchup_points_are_the_recorded_stat_points(cat_world):
    w = cat_world
    w.stats[str(w.home)].update({"points": 14})                    # goals + assists, as recorded
    w.stats[str(w.away)].update({"goals": 8, "assists": 3})        # no points key: goals + assists
    rescore(w)
    m = w.db.matchups.find_one({"_id": w.mid})
    assert (m["home_score"], m["away_score"]) == (14.0, 11.0)      # not the 100 / 90 a scoring formula gave


def test_the_playoff_standings_list_playoff_records_apart_from_the_season(security_db, security_users):
    owner = security_users()
    w = World(security_db, playoff=True)
    try:
        security_db.leagues.update_one({"_id": w.lid}, {"$set": {"commissioner_id": owner["id"]}})
        security_db.teams.update_one({"_id": w.home}, {"$set": {"owner_id": owner["id"]}})
        run(lambda db: separate_playoff_results(db, str(w.lid)))
        r = requests.get(f"{_base()}/api/leagues/{w.lid}/playoff-standings", headers=owner["headers"])
        assert r.status_code == 200, r.text
        rows = {x["team_name"]: x for x in r.json()["standings"]}
        assert rows["Home"]["playoff"]["wins"] == 1 and rows["Away"]["playoff"]["losses"] == 1
        s = requests.get(f"{_base()}/api/leagues/{w.lid}/standings", headers=owner["headers"]).json()["standings"]
        assert {x["team_name"]: x["wins"] for x in s}["Home"] == 4          # the season standings exclude the playoff win
    finally:
        w.cleanup()
