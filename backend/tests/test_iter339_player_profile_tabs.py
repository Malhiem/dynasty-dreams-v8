"""The player profile page: bio and fantasy points, game log, rolling windows, ownership across leagues, transactions, weekly usage."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

NOW = datetime.now(timezone.utc)


@pytest.fixture
def world(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    mark = uuid.uuid4().hex[:8]
    skater = str(db.players.insert_one({"name": f"Prof {mark} skater", "position": "C", "team": "ZPF", "goals": 10, "assists": 20, "points": 30, "games_played": 20,
                                        "date_of_birth": "2004-05-05"}).inserted_id)
    goalie = str(db.players.insert_one({"name": f"Prof {mark} goalie", "position": "G", "team": "ZPF", "wins": 5, "saves": 200, "games_played": 8}).inserted_id)
    ctx = {"db": db, "team": private_team, "league_id": league_id, "owner": private_team["owner"], "skater": skater, "goalie": goalie,
           "stranger": security_users(), "mark": mark}
    try:
        yield ctx
    finally:
        db.players.delete_many({"_id": {"$in": [ObjectId(skater), ObjectId(goalie)]}})
        for coll in ("player_game_logs", "player_news", "activity_feed", "matchups", "games", "scoring_configs"):
            db[coll].delete_many({"$or": [{"player_id": {"$in": [skater, goalie]}}, {"league_id": league_id}, {"nhl_game_id": {"$regex": mark}}]})


def get(world, path, who="owner", **params):
    headers = (world[who] if who != "none" else {"headers": {}})["headers"]
    return requests.get(f"{API_URL}/api/players/{path}", params=params, headers=headers, timeout=20)


def test_a_player_card_shows_age_and_in_a_league_the_owner_points_and_minor_rules(world):
    plain = get(world, world["skater"]).json()
    assert plain["age"] >= 21 and plain["birth_date"] == "2004-05-05" and plain["eligible_positions"] == ["C"]
    assert get(world, "not-an-id").status_code == 422
    assert get(world, str(ObjectId())).status_code == 404

    world["db"].teams.update_one({"_id": ObjectId(world["team"]["id"])}, {"$set": {"roster": [world["skater"]], "name": "Holders"}})
    world["db"].leagues.update_one({"_id": ObjectId(world["league_id"])}, {"$set": {"minors_max_age": 30, "minors_max_career_games": 1000}})
    card = get(world, world["skater"], league_id=world["league_id"]).json()
    assert card["owned_by_team_id"] == world["team"]["id"] and card["owned_by_team_name"] == "Holders"
    assert card["minors_criteria"]["max_age"] == 30 and card["minors_criteria"]["max_career_games"] == 1000
    assert card["minors_eligible"] is True and "fantasy_points_per_game" in card
    free = get(world, world["goalie"], league_id=world["league_id"]).json()
    assert free["owned_by_team_id"] is None and free["eligible_positions"] == ["G"]
    missing_league = get(world, world["goalie"], league_id=str(ObjectId())).json()
    assert missing_league["fantasy_points"] is None


def test_career_history_without_an_nhl_id_says_so(world):
    body = get(world, f"{world['skater']}/historical-stats").json()
    assert body["seasons"] == [] and body["career_totals"] is None and "No NHL ID" in body["note"]
    assert get(world, f"{ObjectId()}/historical-stats").status_code == 404


def test_recent_games_show_the_opponent_home_or_away_and_points_by_the_leagues_scoring(world):
    db = world["db"]
    gid = f"{world['mark']}-g1"
    db.games.insert_one({"nhl_game_id": gid, "home_team_abbr": "ZPF", "away_team_abbr": "ZZZ"})
    db.player_game_logs.insert_many([
        {"player_id": world["skater"], "nhl_game_id": gid, "team_abbr": "ZPF", "date": "2026-11-02", "date_dt": NOW - timedelta(days=2), "goals": 1, "assists": 1, "points": 2, "sog": 4, "toi": "18:00"},
        {"player_id": world["skater"], "nhl_game_id": gid, "team_abbr": "ZZZ", "date": "2026-11-01", "date_dt": NOW - timedelta(days=3), "goals": 0, "points": 0},
        {"player_id": world["skater"], "date": "2026-10-30", "date_dt": NOW - timedelta(days=5), "goals": 3, "points": 3},
    ])
    body = get(world, f"{world['skater']}/recent-games").json()
    assert body["is_goalie"] is False
    games = body["games"]
    assert [g["date"] for g in games] == ["2026-11-02", "2026-11-01", "2026-10-30"], "newest first"
    assert (games[0]["opponent"], games[0]["home_away"]) == ("ZZZ", "home")
    assert (games[1]["opponent"], games[1]["home_away"]) == ("ZPF", "away")
    assert (games[2]["opponent"], games[2]["home_away"]) == (None, None)
    assert len(get(world, f"{world['skater']}/recent-games", limit=1).json()["games"]) == 1
    assert get(world, f"{world['skater']}/recent-games", league_id=world["league_id"]).status_code == 200
    assert get(world, f"{ObjectId()}/recent-games").status_code == 404


def test_rolling_windows_split_the_last_week_from_the_week_before(world):
    log = lambda days, goals: {"player_id": world["goalie"], "date_dt": NOW - timedelta(days=days), "goals": goals, "wins": 1, "saves": 25, "goals_against": 2}
    world["db"].player_game_logs.insert_many([log(1, 0), log(3, 0), log(9, 1), log(20, 0), log(50, 0)])
    body = get(world, f"{world['goalie']}/recent-performance", league_id=world["league_id"]).json()
    w = body["windows"]
    assert body["is_goalie"] is True
    assert (w["last_7d"]["games_played"], w["prev_7d"]["games_played"], w["last_14d"]["games_played"], w["last_30d"]["games_played"]) == (2, 1, 3, 4)
    assert w["last_7d"]["saves"] == 50 and w["last_30d"]["wins"] == 4 and w["last_14d"]["goals_against"] == 6
    assert get(world, f"{ObjectId()}/recent-performance").status_code == 404


def test_news_and_transactions_for_a_player(world):
    db = world["db"]
    db.player_news.insert_many([{"player_id": world["skater"], "headline": "older", "published_at": NOW - timedelta(days=3)},
                                {"player_id": world["skater"], "headline": "newer", "published_at": NOW},
                                {"player_id": world["skater"], "headline": "text date", "published_at": "2020-01-01"}])
    news = get(world, f"{world['skater']}/news", limit=2).json()["news"]
    assert [n["headline"] for n in news] == ["newer", "older"] and news[0]["published_at"].startswith(str(NOW.year))
    assert get(world, f"{world['skater']}/news").json()["news"][-1]["published_at"] == "2020-01-01"
    db.activity_feed.insert_many([
        {"league_id": world["league_id"], "event_type": "roster_add", "metadata": {"player_id": world["skater"]}, "created_at": NOW - timedelta(days=2)},
        {"league_id": world["league_id"], "event_type": "trade_executed", "metadata": {"player_ids": [world["skater"], "x"]}, "created_at": NOW},
        {"league_id": world["league_id"], "event_type": "chat_message", "metadata": {"player_id": world["skater"]}, "created_at": NOW},
        {"league_id": "other-league", "event_type": "roster_drop", "metadata": {"player_id": world["skater"]}, "created_at": NOW - timedelta(days=1)},
    ])
    mine = get(world, f"{world['skater']}/transactions", league_id=world["league_id"]).json()["transactions"]
    assert [t["event_type"] for t in mine] == ["trade_executed", "roster_add"]
    everywhere = get(world, f"{world['skater']}/transactions", limit=2).json()["transactions"]
    assert len(everywhere) == 2


def test_cross_league_ownership_lists_my_leagues_and_which_team_holds_the_player(world):
    db = world["db"]
    assert get(world, f"{world['skater']}/cross-league-ownership", who="none").status_code == 401
    nobody = get(world, f"{world['skater']}/cross-league-ownership", who="stranger").json()
    assert nobody["leagues"] == []
    db.teams.update_one({"_id": ObjectId(world["team"]["id"])}, {"$set": {"roster": [world["skater"]]}})
    mine = get(world, f"{world['skater']}/cross-league-ownership").json()["leagues"]
    assert mine and mine[0]["league_id"] == world["league_id"] and mine[0]["owned_by_me"] is True and mine[0]["is_free_agent"] is False
    free = {r["league_id"]: r for r in get(world, f"{world['goalie']}/cross-league-ownership").json()["leagues"]}[world["league_id"]]
    assert free["is_free_agent"] is True and free["owned_by_me"] is False and free["owned_by_team_id"] is None


def test_weekly_usage_shows_the_slot_and_result_for_a_leagues_members_only(world):
    db, team_id, league_id = world["db"], world["team"]["id"], world["league_id"]
    path = f"{world['skater']}/usage"
    assert get(world, path, who="none", league_id=league_id).status_code == 401
    assert get(world, path, who="stranger", league_id=league_id).status_code == 403
    assert get(world, path, league_id=league_id).json()["weeks"] == [], "nobody holds the player"
    db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {"roster": [world["skater"]], "lineup": {world["skater"]: {"section": "bench", "slot": None}}}})
    assert get(world, path, league_id=league_id).json()["weeks"] == [], "no matchups yet"
    db.matchups.insert_many([
        {"league_id": league_id, "week": 1, "home_team_id": team_id, "away_team_id": "x", "away_team_name": "Them", "home_score": 5, "away_score": 3, "status": "completed"},
        {"league_id": league_id, "week": 2, "home_team_id": "y", "away_team_id": team_id, "home_team_name": "Other", "home_score": 4, "away_score": 4, "status": "final"},
        {"league_id": league_id, "week": 3, "home_team_id": "y", "away_team_id": team_id, "home_team_name": "Other", "home_score": 9, "away_score": 1, "status": "completed"},
        {"league_id": league_id, "week": 4, "home_team_id": team_id, "away_team_id": "x", "status": "scheduled"},
        {"league_id": league_id, "week": 5, "home_team_id": "p", "away_team_id": "q"},
    ])
    weeks = get(world, path, league_id=league_id).json()["weeks"]
    assert [(w["week"], w["result"]) for w in weeks] == [(1, "W"), (2, "T"), (3, "L"), (4, None)]
    assert weeks[0]["opponent_name"] == "Them" and weeks[1]["opponent_name"] == "Other"
    assert (weeks[0]["section"], weeks[0]["is_active"], weeks[0]["score_for"], weeks[0]["score_against"]) == ("bench", False, 5, 3)
    db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {"lineup": {}}})
    assert get(world, path, league_id=league_id).json()["weeks"][0]["is_active"] is True


def test_only_admins_can_run_the_status_flag_sweep(world):
    db = world["db"]
    post = lambda who, **q: requests.post(f"{API_URL}/api/players/sync-status-flags", params=q, headers=world[who]["headers"], timeout=60)
    assert post("owner").status_code == 403
    db.users.update_one({"_id": ObjectId(world["owner"]["id"])}, {"$set": {"role": "admin"}})
    db.teams.update_one({"_id": ObjectId(world["team"]["id"])}, {"$set": {"roster": [world["skater"], world["goalie"]]}})
    first = post("owner", league_id=world["league_id"])
    assert first.status_code == 200, first.text
    again = post("owner", league_id=world["league_id"])
    assert again.status_code == 200
