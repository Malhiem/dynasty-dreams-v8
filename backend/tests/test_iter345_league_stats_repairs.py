"""Commissioner repairs: re-deriving standings from played games, and refreshing the trade-block stat lines."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, who=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=20, **kw)


@pytest.fixture
def repair(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    co, rival, stranger = security_users(), security_users(), security_users()
    team_b = str(db.teams.insert_one({"league_id": league_id, "name": "Beta", "owner_id": rival["id"], "roster": [], "wins": 9, "losses": 9}).inserted_id)
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"name": "Alpha", "wins": 5, "points_for": 99.0}})
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"co_commissioners": [co["id"]]}})
    yield {"db": db, "league_id": league_id, "commissioner": private_team["owner"], "co": co, "rival": rival, "stranger": stranger, "a": private_team["id"], "b": team_b}
    for coll in ("matchups", "trade_block", "audit_log", "week_summaries"):
        db[coll].delete_many({"league_id": league_id})


def test_recalculating_rebuilds_records_from_completed_regular_season_games(repair):
    db, a, b, league_id = repair["db"], repair["a"], repair["b"], repair["league_id"]
    path = f"/leagues/{league_id}/recalculate-stats"
    assert call("POST", path).status_code == 401
    assert call("POST", path, repair["rival"]).status_code == 403
    assert call("POST", path, repair["stranger"]).status_code == 403
    assert call("POST", f"/leagues/{ObjectId()}/recalculate-stats", repair["commissioner"]).status_code == 404
    db.matchups.insert_many([
        {"league_id": league_id, "status": "completed", "week": 1, "home_team_id": a, "away_team_id": b, "home_score": 10.5, "away_score": 4, "winner": a},
        {"league_id": league_id, "status": "completed", "week": 2, "home_team_id": b, "away_team_id": a, "home_score": 7, "away_score": 3, "winner": b},
        {"league_id": league_id, "status": "completed", "week": 3, "home_team_id": a, "away_team_id": b, "home_score": 5, "away_score": 5, "winner": None},
        {"league_id": league_id, "status": "completed", "week": 4, "home_team_id": a, "away_team_id": b, "home_score": 99, "away_score": 0, "winner": a, "is_playoff": True},
        {"league_id": league_id, "status": "completed", "week": 5, "home_team_id": a, "away_team_id": b, "home_score": 99, "away_score": 0, "winner": a, "is_consolation": True},
        {"league_id": league_id, "status": "scheduled", "week": 6, "home_team_id": a, "away_team_id": b, "home_score": 50, "away_score": 0},
        {"league_id": league_id, "status": "completed", "week": 7, "home_team_id": "outsider", "away_team_id": a, "home_score": 1, "away_score": 2, "winner": a},
    ])
    done = call("POST", path, repair["co"]).json()
    assert done["completed_matchups"] == 6 and done["teams_changed"] == 2
    team = lambda tid: db.teams.find_one({"_id": ObjectId(tid)})
    alpha, beta = team(a), team(b)
    assert (alpha["wins"], alpha["losses"], alpha["ties"], alpha["points_for"], alpha["points_against"]) == (2, 1, 1, 20.5, 17.0)
    assert (beta["wins"], beta["losses"], beta["ties"], beta["points_for"], beta["points_against"]) == (1, 1, 1, 16.0, 18.5)
    diff = next(d for d in done["diffs"] if d["team_id"] == a)
    assert diff["before"]["wins"] == 5 and diff["after"]["wins"] == 2 and diff["team_name"] == "Alpha"
    assert alpha["playoff_wins"] == 1 and alpha["consolation_wins"] == 1, "playoff and consolation games count in their own records"
    audit = db.audit_log.find_one({"league_id": league_id, "action": "league_stats_recalculated"})
    assert audit["role"] == "co_commissioner" and audit["diff"] == {"completed_matchups": 6, "teams_changed": 2}
    again = call("POST", path, repair["commissioner"]).json()
    assert again["teams_changed"] == 0 and again["diffs"] == [], "running it again changes nothing"
    assert db.audit_log.find_one({"league_id": league_id, "role": "commissioner"})


def test_refreshing_the_trade_block_updates_stat_lines_and_recent_form(repair):
    db, a, league_id = repair["db"], repair["a"], repair["league_id"]
    path = f"/leagues/{league_id}/trade-block/refresh-stats"
    assert call("POST", path, repair["rival"]).status_code == 403
    assert call("POST", f"/leagues/{ObjectId()}/trade-block/refresh-stats", repair["commissioner"]).status_code == 404
    player = str(db.players.insert_one({"name": "Blocked", "position": "C", "goals": 4, "assists": 6, "points": 10, "plus_minus": 2, "games_played": 5}).inserted_id)
    seasonal = str(db.players.insert_one({"name": "Seasonal", "position": "C", "season_stats": {"goals": 20, "assists": 10, "points": 30, "plus_minus": -3, "games_played": 15}}).inserted_id)
    db.trade_block.insert_many([
        {"league_id": league_id, "item_type": "player", "player_id": player, "team_id": a},
        {"league_id": league_id, "item_type": "player", "player_id": seasonal},
        {"league_id": league_id, "item_type": "player", "player_id": str(ObjectId())},
        {"league_id": league_id, "item_type": "player", "player_id": "not-an-id"},
        {"league_id": league_id, "item_type": "player"},
        {"league_id": league_id, "item_type": "pick", "player_id": player},
    ])
    db.week_summaries.insert_many([{"league_id": league_id, "team_id": a, "week": w, "points_for": pf} for w, pf in ((1, 100.0), (2, 10.0), (3, 20.0), (4, 30.0))])
    try:
        done = call("POST", path, repair["co"]).json()
        assert done == {"league_id": league_id, "items_refreshed": 2}
        blocked = db.trade_block.find_one({"league_id": league_id, "player_id": player, "item_type": "player"})
        assert (blocked["goals"], blocked["assists"], blocked["points"], blocked["plus_minus"], blocked["games_played"]) == (4, 6, 10, 2, 5)
        assert blocked["fantasy_ppg"] == round(blocked["fantasy_points"] / 5, 2)
        assert blocked["recent_form_ppw"] == 20.0, "the average of the last three weeks: 20, 30 and 10"
        row = db.trade_block.find_one({"league_id": league_id, "player_id": seasonal})
        assert (row["goals"], row["points"], row["plus_minus"], row["games_played"]) == (20, 30, -3, 15) and "recent_form_ppw" not in row
    finally:
        db.players.delete_many({"_id": {"$in": [ObjectId(player), ObjectId(seasonal)]}})
