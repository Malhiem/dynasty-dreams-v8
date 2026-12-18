"""Daily scoring for a matchup period: which games count for a team, and for how many points.

A game counts only when it was played inside the period, the team owned the player at puck drop, and the player
was in an active lineup slot (forward, defense or goalie) at puck drop.
"""
from datetime import datetime, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

SKATER_WEIGHTS = {"goals": 3, "assists": 2}
GOALIE_WEIGHTS = {"saves": 0.2, "goals_against": -1, "wins": 5}


def _utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=None)  # Mongo stores naive UTC


def _daily(league_id, team_id, headers=None, **params):
    return requests.get(f"{API_URL}/api/matchups/{league_id}/daily-scoring", params={"team_id": team_id, **params},
                        headers=headers or {}, timeout=20)


@pytest.fixture
def period(private_team, security_db):
    """League with 7-day periods starting 2026-10-07 and two players on the team.

    Period 1 is Oct 7-13, period 2 is Oct 14-20. Skater A was added on Oct 9, sat on the bench until Oct 12 and
    then moved to a forward slot. Goalie G was on the team all along with no lineup history.
    """
    league_id, team_id = private_team["league_id"], private_team["id"]
    db = security_db
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"season_start_date": "2026-10-07", "matchup_length_days": 7}})
    db.scoring_configs.insert_one({"league_id": league_id, "skater_scoring": SKATER_WEIGHTS, "goalie_scoring": GOALIE_WEIGHTS})
    skater = str(db.players.insert_one({"name": "TEST_iter323_skater", "position": "C", "team": "TOR", "live_stats": {
        "9001": {"goals": 1},                                  # Oct 8: before the team owned him
        "9002": {"goals": 1},                                  # Oct 10: owned, but on the bench
        "9005": {"goals": 2, "assists": 1, "shots": 4},        # Oct 13: owned and in a forward slot -> 8.0 points
        "9003": {"goals": 1, "assists": 1},                    # Oct 15 (UTC): period 2 -> 5.0 points
        "9006": {"goals": 1, "updated_at": "2026-10-12T20:00:00"},  # no game record: dated by when the stats arrived -> 3.0
        "abc": {"goals": 9},                                   # not a game id and no date: ignored
    }}).inserted_id)
    goalie = str(db.players.insert_one({"name": "TEST_iter323_goalie", "position": "G", "player_type": "goalie", "team": "MTL",
                                        "live_stats": {"9002": {"saves": 30, "goals_against": 2, "wins": 1}}}).inserted_id)
    for gid, start in ((9001, "2026-10-08T23:00:00Z"), (9002, "2026-10-10T23:00:00Z"), (9005, "2026-10-13T23:00:00Z"),
                       (9003, "2026-10-15T00:30:00Z")):
        db.games.insert_one({"nhl_game_id": gid, "start_time": start, "date": start[:10]})
    db.player_ownership_periods.insert_many([
        {"player_id": skater, "team_id": team_id, "league_id": league_id, "acquired_at": _utc("2026-10-09T00:00:00"), "released_at": None},
        {"player_id": goalie, "team_id": team_id, "league_id": league_id, "acquired_at": _utc("2026-10-01T00:00:00"), "released_at": None},
    ])
    db.lineup_status_periods.insert_many([
        {"player_id": skater, "team_id": team_id, "league_id": league_id, "position": "bench",
         "started_at": _utc("2026-10-09T00:00:00"), "ended_at": _utc("2026-10-12T00:00:00")},
        {"player_id": skater, "team_id": team_id, "league_id": league_id, "position": "forward",
         "started_at": _utc("2026-10-12T00:00:00"), "ended_at": None},
    ])
    try:
        yield {**private_team, "skater": skater, "goalie": goalie, "headers": private_team["owner"]["headers"]}
    finally:
        db.players.delete_many({"_id": {"$in": [ObjectId(skater), ObjectId(goalie)]}})
        db.games.delete_many({"nhl_game_id": {"$in": [9001, 9002, 9003, 9005]}})
        for collection in ("scoring_configs", "player_ownership_periods", "lineup_status_periods", "matchups"):
            db[collection].delete_many({"league_id": league_id})


def _rows(body):
    return {row["name"]: row for row in body["players"]}


def test_only_members_can_read_a_teams_daily_scoring(period, security_users):
    assert _daily(period["league_id"], period["id"]).status_code == 401
    assert _daily(period["league_id"], period["id"], security_users()["headers"]).status_code in (403, 404)
    assert _daily(period["league_id"], str(ObjectId()), period["headers"]).status_code == 404
    assert _daily(period["league_id"], "not-an-id", period["headers"]).status_code in (400, 404)


def test_a_game_counts_only_if_the_team_owned_the_player_and_started_him_at_puck_drop(period):
    body = _daily(period["league_id"], period["id"], period["headers"], week=1).json()
    skater = _rows(body)["TEST_iter323_skater"]
    assert skater["total_games"] == 2, "Oct 13 (owned, forward) and the dated-by-arrival game on Oct 12"
    assert skater["total_fpts"] == 11.0 and skater["total_goals"] == 3 and skater["total_assists"] == 1 and skater["total_shots"] == 4
    assert set(skater["daily"]) == {"2026-10-12", "2026-10-13"}, "Oct 8 was before he was owned; Oct 10 he was benched"
    assert skater["daily"]["2026-10-13"] == {"fpts": 8.0, "goals": 2, "assists": 1, "shots": 4, "saves": 0,
                                             "goals_against": 0, "wins": 0, "games": 1}


def test_goalies_are_scored_with_goalie_weights_and_the_period_is_totalled_by_day(period):
    body = _daily(period["league_id"], period["id"], period["headers"], week=1).json()
    goalie = _rows(body)["TEST_iter323_goalie"]
    assert goalie["is_goalie"] is True and goalie["total_fpts"] == 9.0   # 30 saves x 0.2, 2 against, 1 win
    assert (goalie["total_saves"], goalie["total_goals_against"], goalie["total_wins"]) == (30, 2, 1)
    assert body["daily_totals"]["2026-10-10"] == 9.0 and body["daily_totals"]["2026-10-13"] == 8.0
    assert body["period_total_fpts"] == 20.0
    assert [row["name"] for row in body["players"]] == ["TEST_iter323_skater", "TEST_iter323_goalie"], "best scorer first (11.0 then 9.0)"


def test_the_period_dates_and_labels_follow_the_league_calendar(period):
    body = _daily(period["league_id"], period["id"], period["headers"], week=2).json()
    assert body["week"] == 2 and body["period_start"] == "2026-10-14" and body["period_end"] == "2026-10-20"
    assert body["days"][0] == "2026-10-14" and len(body["days"]) == 7 and body["day_labels"][0] == "Wed 10/14"
    skater = _rows(body)["TEST_iter323_skater"]
    assert skater["total_fpts"] == 5.0 and list(skater["daily"]) == ["2026-10-15"], "a late-night game is dated by its UTC start"
    assert _rows(body)["TEST_iter323_goalie"]["total_games"] == 0


def test_without_a_week_the_next_unplayed_week_is_used_and_week_one_when_none_is_scheduled(period, security_db):
    assert _daily(period["league_id"], period["id"], period["headers"]).json()["week"] == 1
    security_db.matchups.insert_many([{"league_id": period["league_id"], "week": 3, "status": "scheduled"},
                                      {"league_id": period["league_id"], "week": 2, "status": "in_progress"}])
    assert _daily(period["league_id"], period["id"], period["headers"]).json()["week"] == 2


def test_a_missing_or_unreadable_season_start_falls_back_to_the_default_calendar(period, security_db):
    for value in ("garbage", None):
        security_db.leagues.update_one({"_id": ObjectId(period["league_id"])}, {"$set": {"season_start_date": value}})
        assert _daily(period["league_id"], period["id"], period["headers"], week=1).json()["period_start"] == "2025-10-07"


def test_a_team_with_no_ownership_history_uses_its_roster_until_the_league_is_backfilled(period, security_db):
    security_db.player_ownership_periods.delete_many({"league_id": period["league_id"]})
    security_db.teams.update_one({"_id": ObjectId(period["id"])}, {"$set": {"roster": [period["goalie"]]}})
    body = _daily(period["league_id"], period["id"], period["headers"], week=1).json()
    assert [row["name"] for row in body["players"]] == ["TEST_iter323_goalie"], "falls back to the current roster, once"

    security_db.leagues.update_one({"_id": ObjectId(period["league_id"])}, {"$set": {"ownership_backfilled_at": datetime.now(timezone.utc)}})
    body = _daily(period["league_id"], period["id"], period["headers"], week=1).json()
    assert body["players"] == [] and body["period_total_fpts"] == 0.0 and set(body["daily_totals"].values()) == {0.0}
    assert body["team_name"] and len(body["days"]) == 7
