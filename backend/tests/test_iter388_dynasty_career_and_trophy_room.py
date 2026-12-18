"""A player's dynasty career and a league's trophy room are built from the saved season snapshots."""
import uuid

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def get(path, user=None):
    return requests.get(f"{API_URL}/api{path}", headers=(user or {}).get("headers"), timeout=20)


def season(league_id, year, champion, **extra):
    def team(tid, name, points, roster, **awards):
        return {"team_id": tid, "team_name": name, "points_for": points, "roster": roster, "awards": awards}
    return {
        "league_id": league_id, "season_year": year, "scoring_format": "head_to_head", "champion_team_name": champion,
        "teams": [
            team("t-a", "Aces", 900.0, ["skater-1", "goalie-1"], division_winner_at="x"),
            team("t-b", "Blades", 700.0, ["dman-1", "skater-2"], conference_winner_at="x", consolation_won_at="x"),
        ],
        "players": [
            {"player_id": "skater-1", "name": "Sniper One", "position": "C", "team": "AAA", "season_stats": {"points": 100, "plus_minus": 10}},
            {"player_id": "skater-2", "name": "Depth Two", "position": "LW", "team": "BBB", "season_stats": {"points": 30}},
            {"player_id": "dman-1", "name": "Blue Liner", "position": "D", "team": "CCC", "season_stats": {"points": 60}},
            {"player_id": "goalie-1", "name": "Wall One", "position": "G", "team": "DDD", "season_stats": {"wins": 30, "saves": 1500, "goals_against": 150, "shutouts": 5}},
        ],
        **extra,
    }


def test_the_trophy_room_awards_each_season_and_ranks_the_hall_of_fame(private_team, security_users, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"scoring_format": "head_to_head"}})
    try:
        security_db.league_seasons.insert_many([season(league, 2025, "Aces"), season(league, 2026, "Blades")])
        room = get(f"/leagues/{league}/trophy-room", owner).json()
        assert [s["season_year"] for s in room["seasons"]] == [2026, 2025], "newest season first"
        newest = room["seasons"][0]
        assert newest["champion"]["team_name"] == "Blades" and newest["presidents_trophy"]["team_name"] == "Aces"
        assert [t["team_name"] for t in newest["division_winners"]] == ["Aces"] and [t["team_name"] for t in newest["conference_winners"]] == ["Blades"]
        assert newest["consolation_winner"]["team_name"] == "Blades"
        assert newest["season_mvp"]["player_name"] == "Sniper One" and newest["season_mvp"]["points"] == 101.0 and newest["season_mvp"]["owner_team_name"] == "Aces"
        assert newest["best_goalie"]["player_name"] == "Wall One" and newest["best_defenseman"]["player_name"] == "Blue Liner" and newest["playoff_mvp"] is None
        banners = {b["team_name"]: [x["type"] for x in b["banners"]] for b in room["team_banners"]}
        assert banners["Aces"].count("championship") == 1 and banners["Blades"].count("championship") == 1 and "consolation" in banners["Blades"]
        hof = {p["player_id"]: len(p["trophies"]) for p in room["hall_of_fame"]}
        assert hof == {"skater-1": 2, "goalie-1": 2, "dman-1": 2}
        assert get(f"/leagues/{'0' * 24}/trophy-room", owner).status_code in (403, 404)
        assert get(f"/leagues/{league}/trophy-room", security_users()).status_code == 403
    finally:
        security_db.league_seasons.delete_many({"league_id": league})


def test_switched_off_trophies_are_left_out_of_the_room(private_team, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"scoring_format": "head_to_head", "trophies_enabled": {"season_mvp": False, "presidents_trophy": False}}})
    try:
        security_db.league_seasons.insert_one(season(league, 2026, "Aces"))
        only = get(f"/leagues/{league}/trophy-room", owner).json()["seasons"][0]
        assert only["season_mvp"] is None and only["presidents_trophy"] is None and only["champion"]["team_name"] == "Aces"
    finally:
        security_db.league_seasons.delete_many({"league_id": league})


def test_a_players_dynasty_career_lists_each_season_owner_awards_and_championships(security_db):
    league = str(security_db.leagues.insert_one({"name": f"TEST_career_{uuid.uuid4().hex[:6]}", "sport": "nhl", "scoring_format": "head_to_head", "is_private": False}).inserted_id)
    pid = f"career-{uuid.uuid4().hex[:6]}"
    try:
        for year, champion in ((2024, "Aces"), (2025, "Blades")):
            snap = season(league, year, champion)
            snap["players"][0]["player_id"] = pid
            snap["teams"][0]["roster"][0] = pid
            security_db.league_seasons.insert_one(snap)
        orphan = season("not-an-object-id", 2023, None)
        orphan["players"][0]["player_id"] = pid
        security_db.league_seasons.insert_one(orphan)
        career = get(f"/players/{pid}/dynasty-career").json()
        assert [h["season_year"] for h in career["history"]] == [2025, 2024, 2023]
        recent = career["history"][0]
        assert recent["owner_team_name"] == "Aces" and recent["fantasy_points"] == 101.0 and recent["league_name"].startswith("TEST_career_")
        assert [a["label"] for a in recent["awards"]] == ["Season MVP"] and recent["champion"] is False
        assert career["history"][1]["champion"] is True
        assert career["totals"] == {"seasons": 3, "leagues": 2, "awards": 3, "championships": 1}
        assert get(f"/players/{uuid.uuid4().hex}/dynasty-career").json()["totals"] == {"seasons": 0, "leagues": 0, "awards": 0, "championships": 0}
    finally:
        security_db.league_seasons.delete_many({"players.player_id": pid})
        security_db.leagues.delete_one({"_id": ObjectId(league)})
