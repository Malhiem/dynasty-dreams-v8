"""Conditional trades: how each kind of condition (team record, pick, player stat) is measured and compared."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


@pytest.fixture
def world(private_team, security_db):
    """Two teams in a private league (the fixture team plus a rival), a draft pick and three players."""
    league_id, db = private_team["league_id"], security_db
    mine = ObjectId(private_team["id"])
    db.teams.update_one({"_id": mine}, {"$set": {"wins": 7, "losses": 3, "points_for": 500}})
    rival = db.teams.insert_one({"league_id": league_id, "name": "Rival", "wins": 2, "losses": 8, "points_for": 900, "roster": []}).inserted_id
    pick = db.draft_picks.insert_one({"league_id": league_id, "round": 2, "pick_number": 14, "year": 2027}).inserted_id
    tag = uuid.uuid4().hex[:6]
    skater = db.players.insert_one({"name": f"Cond Skater {tag}", "position": "C", "goals": 30, "assists": 12, "games_played": 40}).inserted_id
    goalie = db.players.insert_one({"name": f"Cond Goalie {tag}", "position": "G", "player_type": "goalie", "wins": 20, "saves": 900}).inserted_id
    trade_ids = []
    try:
        yield {**private_team, "mine": str(mine), "rival": str(rival), "pick": str(pick), "skater": str(skater), "goalie": str(goalie),
               "db": db, "trade_ids": trade_ids}
    finally:
        db.trades.delete_many({"_id": {"$in": trade_ids}})
        db.draft_picks.delete_many({"league_id": league_id})
        db.players.delete_many({"_id": {"$in": [skater, goalie]}})


def _evaluate(world, conditions, offered=None, requested=None):
    trade = world["db"].trades.insert_one({
        "league_id": world["league_id"], "status": "accepted", "proposer_team_id": world["mine"], "target_team_id": world["rival"],
        "assets_offered": offered or [], "assets_requested": requested or [], "conditions": conditions,
    }).inserted_id
    world["trade_ids"].append(trade)
    response = requests.post(f"{API_URL}/api/trades/{trade}/evaluate-conditions", headers=world["owner"]["headers"], timeout=15)
    assert response.status_code == 200, response.text
    return response.json()


def _values(body):
    return [(r["actual_value"], r["met"]) for r in body["results"]]


def test_team_record_conditions_read_the_named_team_or_the_side_of_the_trade(world):
    body = _evaluate(world, [
        {"subject_type": "team", "subject": "offered", "metric": "team_wins", "operator": "gte", "threshold": 7},
        {"subject_type": "team", "subject": "requested", "metric": "team_losses", "operator": "gte", "threshold": 9},
        {"subject_type": "team", "team_id": world["rival"], "metric": "team_points_for", "operator": "eq", "threshold": 900},
    ])
    assert _values(body) == [(7.0, True), (8.0, False), (900.0, True)]
    assert body["all_met"] is False, "one unmet condition keeps the whole trade conditional"


def test_team_rank_is_by_points_for_and_milestones_are_yes_or_no(world):
    world["db"].teams.update_one({"_id": ObjectId(world["rival"])}, {"$set": {"playoffs_reached_at": "2026-04-01", "division_winner_at": "x", "championship_won_at": "x"}})
    ranked = _evaluate(world, [
        {"subject_type": "team", "team_id": world["mine"], "metric": "team_rank", "operator": "lte", "threshold": 2},
        {"subject_type": "team", "team_id": world["rival"], "metric": "team_rank", "operator": "lte", "threshold": 1},
    ])
    assert _values(ranked)[1] == (1.0, True), "the rival scored the most points"
    assert _values(ranked)[0][0] >= 2.0

    milestones = _evaluate(world, [
        {"subject_type": "team", "team_id": world["rival"], "metric": metric, "operator": "eq", "threshold": 1}
        for metric in ("made_playoffs", "won_division", "won_conference", "won_championship", "won_consolation", "won_draft_lottery")
    ])
    assert [met for _, met in _values(milestones)] == [True, True, False, True, False, False]


def test_an_unknown_team_scores_zero(world):
    body = _evaluate(world, [{"subject_type": "team", "team_id": "not-an-id", "metric": "team_wins", "operator": "gte", "threshold": 1}])
    assert _values(body) == [(0.0, False)]


def test_pick_conditions_use_the_named_pick_or_the_pick_in_the_trade(world):
    asset = [{"asset_type": "pick", "pick_id": world["pick"]}]
    body = _evaluate(world, [
        {"subject_type": "pick", "subject": "offered", "metric": "pick_slot", "operator": "lte", "threshold": 14},
        {"subject_type": "pick", "pick_id": world["pick"], "metric": "pick_round", "operator": "eq", "threshold": 2},
        {"subject_type": "pick", "subject": "requested", "metric": "pick_slot", "operator": "lte", "threshold": 5},
    ], offered=asset)
    assert _values(body) == [(14.0, True), (2.0, True), (999.0, False)], "no pick on the requested side counts as not drawn"

    world["db"].draft_picks.update_one({"_id": ObjectId(world["pick"])}, {"$unset": {"pick_number": ""}})
    undrawn = _evaluate(world, [{"subject_type": "pick", "pick_id": world["pick"], "metric": "pick_slot", "operator": "lte", "threshold": 5}])
    assert _values(undrawn) == [(999.0, False)], "a pick whose slot is not drawn yet never meets a top-N condition"
    assert _values(_evaluate(world, [{"subject_type": "pick", "pick_id": "bad", "metric": "pick_slot", "operator": "lte", "threshold": 5}])) == [(999.0, False)]


def test_player_conditions_take_the_best_player_on_the_side_and_respect_position(world):
    both = [{"asset_type": "player", "player_id": world["skater"]}, {"asset_type": "player", "player_id": world["goalie"]},
            {"asset_type": "pick", "pick_id": world["pick"]}]
    body = _evaluate(world, [
        {"subject": "offered", "metric": "nhl_goals", "operator": "gte", "threshold": 30},
        {"subject": "offered", "metric": "nhl_wins", "operator": "gte", "threshold": 20},
        {"subject": "offered", "metric": "nhl_saves", "operator": "gte", "threshold": 1000},
        {"subject": "offered", "metric": "games_played", "operator": "eq", "threshold": 40},
        {"player_id": world["goalie"], "metric": "nhl_goals", "operator": "eq", "threshold": 0},
        {"subject": "offered", "metric": "mystery_metric", "operator": "eq", "threshold": 0},
    ], offered=both)
    assert _values(body) == [(30.0, True), (20.0, True), (900.0, False), (40.0, True), (0.0, True), (0.0, True)]


def test_an_unknown_operator_is_never_met_and_threshold_defaults_to_zero(world):
    body = _evaluate(world, [{"subject_type": "team", "team_id": world["mine"], "metric": "team_wins", "operator": "around", "threshold": 7},
                             {"subject_type": "team", "team_id": world["mine"], "metric": "team_wins"}])
    assert _values(body) == [(7.0, False), (7.0, True)]
