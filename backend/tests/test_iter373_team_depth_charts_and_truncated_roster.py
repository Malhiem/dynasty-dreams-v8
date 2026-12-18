"""A team's long-range depth projections and depth lineup (who may edit, what is kept) and the compact roster shown beside the draft room."""
import uuid

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def url(team, suffix):
    return f"{API_URL}/api/teams/{team}/{suffix}"


def test_the_owner_saves_depth_projections_clamped_and_league_members_can_read_them(private_team, security_users, security_db):
    owner, team = private_team["owner"], private_team["id"]
    stranger = security_users()
    body = {"projections": {"p1": [100, 2000, -50, 999], "p2": [10.7, "bad", None], "p3": "not a list", 7: [5]}}
    saved = requests.put(url(team, "depth-projections"), headers=owner["headers"], json=body, timeout=10)
    assert saved.status_code == 200 and saved.json() == {"team_id": team, "saved": True, "count": 3}
    assert requests.get(url(team, "depth-projections"), headers=owner["headers"], timeout=10).json()["projections"] == {"p1": [100, 1500, 0], "p2": [10, 0, 0], "7": [5]}, \
        "values are clamped to 0-1500, only three seasons are kept and junk becomes 0"
    assert requests.get(url(team, "depth-projections"), headers=stranger["headers"], timeout=10).status_code == 403, "only league members may read them"
    assert requests.put(url(team, "depth-projections"), headers=stranger["headers"], json=body, timeout=10).status_code == 403
    assert requests.get(url(team, "depth-projections"), timeout=10).status_code == 401
    assert requests.put(url(str(ObjectId()), "depth-projections"), headers=owner["headers"], json=body, timeout=10).status_code == 404
    assert requests.get(url(str(ObjectId()), "depth-projections"), headers=owner["headers"], timeout=10).status_code == 404
    assert security_db.teams.find_one({"_id": ObjectId(team)})["depth_projections"]["p1"] == [100, 1500, 0]


def test_a_commissioner_can_edit_another_teams_depth_charts_but_a_plain_manager_cannot(private_team, security_users, security_db):
    commissioner, team, league = private_team["owner"], private_team["id"], private_team["league_id"]
    other_team = security_db.teams.insert_one({"league_id": league, "name": "Other", "owner_id": security_users()["id"], "roster": []}).inserted_id
    manager = security_users()
    member_team = security_db.teams.insert_one({"league_id": league, "name": "Member", "owner_id": manager["id"], "roster": []}).inserted_id
    try:
        assert requests.put(url(str(other_team), "depth-lineup"), headers=commissioner["headers"], json={"lineups": {"y0": {"L1-LW": "p1"}}}, timeout=10).status_code == 200
        assert requests.put(url(str(other_team), "depth-projections"), headers=commissioner["headers"], json={"projections": {"p1": [1, 2, 3]}}, timeout=10).status_code == 200
        refused = requests.put(url(team, "depth-lineup"), headers=manager["headers"], json={"lineups": {"y0": {"L1-LW": "p1"}}}, timeout=10)
        assert refused.status_code == 403 and "team owner" in refused.json()["detail"]
        assert requests.put(url(team, "depth-projections"), headers=manager["headers"], json={"projections": {}}, timeout=10).status_code == 403
    finally:
        security_db.teams.delete_many({"_id": {"$in": [other_team, member_team]}})


def test_the_depth_lineup_keeps_only_three_known_seasons_and_filled_slots(private_team, security_users):
    owner, team = private_team["owner"], private_team["id"]
    lineups = {"y0": {"L1-LW": "p1", "L1-C": "", "L1-RW": None, "D1-LD": 55}, "y1": {"L1-LW": "p2"}, "y2": "nope", "y3": {"L1-LW": "p9"}, "y4": {}}
    assert requests.put(url(team, "depth-lineup"), headers=owner["headers"], json={"lineups": lineups}, timeout=10).json() == {"team_id": team, "saved": True}
    assert requests.get(url(team, "depth-lineup"), headers=owner["headers"], timeout=10).json() == {"team_id": team, "lineups": {"y0": {"L1-LW": "p1", "D1-LD": "55"}, "y1": {"L1-LW": "p2"}}}
    outsider = security_users()
    assert requests.get(url(team, "depth-lineup"), headers=outsider["headers"], timeout=10).status_code == 403
    assert requests.get(url(str(ObjectId()), "depth-lineup"), headers=owner["headers"], timeout=10).status_code == 404
    assert requests.put(url(str(ObjectId()), "depth-lineup"), headers=owner["headers"], json={"lineups": {}}, timeout=10).status_code == 404
    assert requests.put(url("nope", "depth-lineup"), headers=owner["headers"], json={"lineups": {}}, timeout=10).status_code in (400, 404, 422)


def test_the_truncated_roster_lists_players_best_first_with_the_stat_bucket_asked_for(private_team, security_users, security_db):
    owner, team = private_team["owner"], private_team["id"]
    tag = uuid.uuid4().hex[:6]
    ids = [security_db.players.insert_one(p).inserted_id for p in (
        {"name": f"Low {tag}", "position": "C", "team": "EDM", "games_played": 10, "goals": 1, "assists": 1, "salary": 900_000},
        {"name": f"High {tag}", "position": "C", "team": "EDM", "games_played": 10, "goals": 10, "assists": 10, "salary": 7_000_000, "stats": {"l7": {"games_played": 3, "goals": 3, "assists": 3}}},
        {"name": f"Goalie {tag}", "position": "G", "team": "TOR", "games_played": 5, "wins": 4, "saves": 120},
    )]
    ids_str = [str(i) for i in ids]
    try:
        security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"roster": ids_str + ["not-in-pool"]}})
        body = requests.get(url(team, "roster-truncated"), headers=owner["headers"], timeout=10).json()
        assert body["stat_filter"] == "season" and {p["name"] for p in body["players"]} == {f"Low {tag}", f"High {tag}", f"Goalie {tag}"}
        points = [p["fantasy_points"] for p in body["players"]]
        assert points == sorted(points, reverse=True) and body["players"][-1]["name"] != "" and set(body["scoring"]) == {"skater", "goalie"}
        goalie = next(p for p in body["players"] if p["position"] == "G")
        assert goalie["games_played"] == 5 and goalie["nhl_team"] == "TOR"
        recent = requests.get(url(team, "roster-truncated"), headers=owner["headers"], params={"stat_filter": "l7"}, timeout=10).json()
        high = next(p for p in recent["players"] if p["name"] == f"High {tag}")
        assert recent["stat_filter"] == "l7" and high["games_played"] == 3
        assert requests.get(url(team, "roster-truncated"), headers=security_users()["headers"], timeout=10).status_code == 403
        assert requests.get(url(str(ObjectId()), "roster-truncated"), headers=owner["headers"], timeout=10).status_code == 404
    finally:
        security_db.players.delete_many({"_id": {"$in": ids}})


def test_the_truncated_roster_falls_back_to_legacy_player_lists_and_is_empty_for_a_team_with_none(private_team, security_db):
    owner, team = private_team["owner"], private_team["id"]
    player = security_db.players.insert_one({"name": "Legacy Player " + uuid.uuid4().hex[:5], "position": "D", "team": "BOS"}).inserted_id
    seeded = security_db.players.insert_one({"name": "Seeded Player " + uuid.uuid4().hex[:5], "position": "C", "team": "BOS"}).inserted_id
    try:
        assert requests.get(url(team, "roster-truncated"), headers=owner["headers"], timeout=10).json() == {"team_id": team, "stat_filter": "season", "players": []}
        security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"player_ids": [str(player)]}})
        assert [p["id"] for p in requests.get(url(team, "roster-truncated"), headers=owner["headers"], timeout=10).json()["players"]] == [str(player)]
        security_db.teams.update_one({"_id": ObjectId(team)}, {"$unset": {"player_ids": ""}})
        security_db.rosters.insert_one({"team_id": team, "players": [str(seeded)]})
        assert [p["id"] for p in requests.get(url(team, "roster-truncated"), headers=owner["headers"], timeout=10).json()["players"]] == [str(seeded)]
    finally:
        security_db.rosters.delete_many({"team_id": team})
        security_db.players.delete_many({"_id": {"$in": [player, seeded]}})
