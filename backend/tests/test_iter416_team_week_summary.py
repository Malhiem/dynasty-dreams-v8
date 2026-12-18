"""A team's live week summary: today's and the week's points, its top performer, its rank movement and its opponent."""
import uuid
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def summary(user, team):
    return requests.get(f"{API_URL}/api/live-scoring/team/{team}/week", headers=user["headers"], timeout=30)


def test_an_empty_roster_has_nothing_to_report_and_outsiders_and_missing_teams_are_refused(private_team, security_users):
    owner, team = private_team["owner"], private_team["id"]
    body = summary(owner, team).json()
    assert body["team_id"] == team and body["daily_fpts"] == 0.0 and body["weekly_fpts"] == 0.0 and body["top_performer"] is None
    assert summary(security_users(), team).status_code == 403
    assert summary(owner, str(ObjectId())).status_code in (403, 404)
    assert summary(owner, "not-an-id").status_code in (400, 403, 404)


def test_points_are_counted_by_how_recent_each_game_is_and_the_best_player_today_is_named(private_team, security_db):
    owner, team, league = private_team["owner"], private_team["id"], private_team["league_id"]
    now = datetime.now(timezone.utc)
    tag = uuid.uuid4().hex[:8]
    sniper = security_db.players.insert_one({"name": f"Sniper {tag}", "position": "C", "team": "AAA", "live_stats": {
        "g-today": {"goals": 2, "assists": 1, "updated_at": now - timedelta(hours=2)},                  # 8 points today
        "g-earlier": {"goals": 1, "updated_at": (now - timedelta(days=3)).isoformat().replace("+00:00", "Z")},   # 3 points this week
        "g-old": {"goals": 5, "updated_at": now - timedelta(days=10)},                                  # outside the week
        "g-garbled": {"goals": 9, "updated_at": "last night"},                                          # unreadable date is ignored
        "g-undated": {"goals": 9},                                                                      # so is a missing one
        "g-naive": {"assists": 1, "updated_at": (now - timedelta(hours=1)).replace(tzinfo=None).isoformat()},   # 2 points, no time zone
    }}).inserted_id
    wall = security_db.players.insert_one({"name": f"Wall {tag}", "position": "G", "player_type": "goalie", "team": "BBB", "live_stats": {
        "g-today": {"wins": 1, "saves": 30, "shutouts": 0, "updated_at": now - timedelta(hours=3)}}}).inserted_id   # 5 + 6 = 11 points today
    security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"roster": [str(sniper), str(wall)], "live_points": 50.0}})
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"scoring_format": "head_to_head"}})
    rival = str(security_db.teams.insert_one({"league_id": league, "name": "Rival", "owner_id": "rival", "roster": [str(sniper)], "live_points": 100.0}).inserted_id)
    security_db.team_rank_snapshots.insert_one({"league_id": league, "team_id": team, "rank": 3, "updated_at": now - timedelta(days=2)})
    security_db.matchups.insert_one({"league_id": league, "week": 4, "status": "in_progress", "home_team_id": team, "away_team_id": rival,
                                     "home_team_name": "Mine", "away_team_name": "Rival"})
    try:
        body = summary(owner, team).json()
        assert body["daily_fpts"] == 21.0 and body["weekly_fpts"] == 24.0
        assert body["top_performer"]["name"] == f"Wall {tag}" and body["top_performer"]["fpts"] == 11.0 and body["top_performer"]["is_goalie"] is True
        assert body["top_performer"]["saves"] == 30 and body["top_performer"]["position"] == "G"
        assert body["rank"] == 2 and body["total_teams"] >= 2 and body["rank_delta"] == 1, "up from third to second"
        assert body["scoring_format"] == "head_to_head"
        assert body["opponent"]["opponent_team_name"] == "Rival" and body["opponent"]["week"] == 4 and body["opponent"]["opponent_weekly_fpts"] > 0
        assert security_db.team_rank_snapshots.find_one({"league_id": league, "team_id": team})["rank"] == 2, "a snapshot older than a day is renewed"
        again = summary(owner, team).json()
        assert again["rank_delta"] == 0, "the fresh snapshot now matches the current rank"
    finally:
        security_db.players.delete_many({"name": {"$regex": f" {tag}$"}})
        security_db.matchups.delete_many({"league_id": league})
        security_db.team_rank_snapshots.delete_many({"league_id": league})
        security_db.teams.delete_one({"_id": ObjectId(rival)})
