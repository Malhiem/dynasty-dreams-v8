"""Player conditions use skater stats for skaters and goalie stats for goalies,
limited to the categories the league tracks."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401
from services.condition_metrics import (
    allowed_metrics, metric_applies, SKATER_STAT_METRICS, GOALIE_STAT_METRICS,
)
from services.trade_engine import _metric_value_for_player

SKATER = {"position": "C", "player_type": "skater", "goals": 20, "assists": 30, "wins": 9, "saves": 5}
GOALIE = {"position": "G", "player_type": "goalie", "goals": 2, "assists": 1, "wins": 20, "saves": 600}


def test_stats_do_not_cross_position_groups():
    assert _metric_value_for_player(SKATER, "nhl_goals") == 20
    assert _metric_value_for_player(SKATER, "nhl_wins") == 0
    assert _metric_value_for_player(SKATER, "nhl_saves") == 0
    assert _metric_value_for_player(GOALIE, "nhl_wins") == 20
    assert _metric_value_for_player(GOALIE, "nhl_saves") == 600
    assert _metric_value_for_player(GOALIE, "nhl_goals") == 0
    assert _metric_value_for_player(GOALIE, "nhl_assists") == 0


def test_shared_metrics_apply_to_both():
    for p in (SKATER, GOALIE):
        assert metric_applies(p, "fantasy_points") and metric_applies(p, "games_played")
    assert not set(SKATER_STAT_METRICS) & set(GOALIE_STAT_METRICS)


def test_allowed_metrics_follow_league_categories():
    cfg = {"skater_scoring": {"goals": 3, "hits": 0.5}, "goalie_scoring": {"saves": 0.2, "shutouts": 3}}
    assert allowed_metrics(SKATER, cfg) == ["nhl_goals", "nhl_hits", "fantasy_points", "live_fantasy_points", "games_played"]
    assert allowed_metrics(GOALIE, cfg) == ["nhl_saves", "nhl_shutouts", "fantasy_points", "live_fantasy_points", "games_played"]


@pytest.fixture
def league(security_db, security_users):
    users = [security_users() for _ in range(2)]
    lg = str(security_db.leagues.insert_one({
        "name": f"i249 {uuid.uuid4().hex[:6]}", "commissioner_id": users[0]["id"], "status": "active",
        "sport": "nhl", "salary_cap_enabled": False,
        "transactions_config": {"trades": {"conditional_trades_enabled": True}},
    }).inserted_id)
    skater = security_db.players.find_one({"player_type": "skater"})
    goalie = security_db.players.find_one({"player_type": "goalie"})
    teams, picks = [], []
    for i, u in enumerate(users):
        tid = str(security_db.teams.insert_one({
            "name": f"i249 team {i}", "league_id": lg, "owner_id": u["id"], "roster": [],
            "lineup": {}, "wins": 0, "losses": 0, "ties": 0, "points_for": 0, "points_against": 0,
        }).inserted_id)
        teams.append({"user": u, "id": tid})
        picks.append(str(security_db.draft_picks.insert_one({
            "league_id": lg, "year": 2031, "round": 1, "original_team_id": tid, "current_team_id": tid,
            "original_team_name": f"i249 team {i}", "trade_history": [], "tradeable": True,
        }).inserted_id))
    try:
        yield {"league": lg, "teams": teams, "picks": picks, "skater": str(skater["_id"]), "goalie": str(goalie["_id"])}
    finally:
        for coll in ("trades", "teams", "draft_picks", "scoring_configs"):
            security_db[coll].delete_many({"league_id": lg})
        security_db.leagues.delete_one({"_id": ObjectId(lg)})


def _propose(lg, player_id, metric):
    a, b = lg["teams"]
    body = {
        "league_id": lg["league"], "target_team_id": b["id"],
        "assets_offered": [{"asset_type": "pick", "pick_id": lg["picks"][0], "pick_year": 2031, "pick_round": "1"}],
        "assets_requested": [{"asset_type": "pick", "pick_id": lg["picks"][1], "pick_year": 2031, "pick_round": "1"}],
        "pick_upgrades": [{"pick_id": lg["picks"][0], "action": "rewrite", "new_round": 1,
                           "condition": {"subject_type": "player", "subject": "offered", "operator": "gte",
                                         "metric": metric, "threshold": 5, "player_id": player_id}}],
    }
    return requests.post(f"{API_URL}/api/trades", json=body, headers=a["user"]["headers"], timeout=30)


def test_skater_with_skater_stat_is_accepted(league):
    assert _propose(league, league["skater"], "nhl_goals").status_code == 200


def test_goalie_with_goalie_stat_is_accepted(league):
    assert _propose(league, league["goalie"], "nhl_saves").status_code == 200


def test_goalie_with_skater_stat_is_refused(league):
    r = _propose(league, league["goalie"], "nhl_goals")
    assert r.status_code == 400 and "goalie" in r.json()["detail"]


def test_skater_with_goalie_stat_is_refused(league):
    r = _propose(league, league["skater"], "nhl_wins")
    assert r.status_code == 400 and "skater" in r.json()["detail"]


def test_shared_metric_works_for_both(league):
    assert _propose(league, league["goalie"], "games_played").status_code == 200
    assert _propose(league, league["skater"], "fantasy_points").status_code == 200


def test_untracked_category_is_refused(league, security_db):
    security_db.scoring_configs.insert_one({
        "league_id": league["league"], "skater_scoring": {"goals": 3}, "goalie_scoring": {"wins": 5}})
    assert _propose(league, league["skater"], "nhl_goals").status_code == 200
    r = _propose(league, league["skater"], "nhl_assists")
    assert r.status_code == 400 and "doesn't track" in r.json()["detail"]


def test_web_mobile_and_server_offer_the_same_player_stats():
    """The three lists are kept by hand; this fails if one drifts."""
    import re
    from pathlib import Path
    from services.condition_metrics import GOALIE_STAT_METRICS, SHARED_PLAYER_METRICS
    root = Path(__file__).resolve().parents[2]
    expected = {
        "skater": set(SKATER_STAT_METRICS), "goalie": set(GOALIE_STAT_METRICS), "shared": set(SHARED_PLAYER_METRICS),
    }
    for path, quote in (("frontend/src/lovable/lib/conditionMetrics.js", '"'), ("mobile/src/lib/tradeMaker.js", "'")):
        text = (root / path).read_text()
        def block(name):
            body = text[text.index(f"export const {name} = ["):]
            return set(re.findall(r"value: " + quote + r"([a-z_]+)" + quote, body[: body.index("\n]")]))
        assert block("SKATER_METRICS") == expected["skater"], path
        assert block("GOALIE_METRICS") == expected["goalie"], path
        assert block("SHARED_PLAYER_METRICS") == expected["shared"], path
    # each metric key is a value the server's condition model accepts
    from trade_waiver_engine import TradeConditionMetric
    accepted = {m.value for m in TradeConditionMetric}
    assert set().union(*expected.values()) <= accepted


def test_a_stat_condition_without_a_named_player_is_still_accepted(league):
    """It is judged on the best of the offered players, as before."""
    assert _propose(league, None, "nhl_goals").status_code == 200
