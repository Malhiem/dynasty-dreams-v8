"""A team's own trophy room: its banners and the league-wide player trophies won by players on its roster."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def room(user, team):
    return requests.get(f"{API_URL}/api/teams/{team}/trophy-room", headers=user["headers"], timeout=20)


def snapshot(league, year, mine, rival):
    def team(tid, name, points, roster, **awards):
        return {"team_id": tid, "team_name": name, "points_for": points, "roster": roster, "wins": 10, "losses": 4, "ties": 0, "awards": awards}
    return {
        "league_id": league, "season_year": year, "scoring_format": "head_to_head", "champion_team_name": "Mine",
        "teams": [
            team(mine, "Mine", 900.0, ["skater-1", "goalie-1"], championship_won_at="x", runner_up_at="x", division_winner_at="x",
                 conference_winner_at="x", consolation_won_at="x"),
            team(rival, "Rival", 700.0, ["dman-1"]),
        ],
        "players": [
            {"player_id": "skater-1", "name": "Sniper One", "position": "C", "team": "AAA", "season_stats": {"points": 100}},
            {"player_id": "dman-1", "name": "Blue Liner", "position": "D", "team": "CCC", "season_stats": {"points": 60}},
            {"player_id": "goalie-1", "name": "Wall One", "position": "G", "team": "DDD", "season_stats": {"wins": 30, "saves": 1500, "goals_against": 150, "shutouts": 5}},
        ],
    }


def test_a_team_sees_its_banners_seasons_and_the_trophies_its_players_won(private_team, security_users, security_db):
    league, owner, mine = private_team["league_id"], private_team["owner"], private_team["id"]
    rival = str(ObjectId())
    try:
        security_db.league_seasons.insert_many([snapshot(league, 2025, mine, rival), snapshot(league, 2026, mine, rival)])
        body = room(owner, mine).json()
        assert body["team_id"] == mine and body["team_name"] == "Security fixture team" and body["league_id"] == league
        assert [s["year"] for s in body["seasons_played"]] == [2026, 2025] and body["seasons_played"][0]["wins"] == 10
        kinds = [b["type"] for b in body["banners"] if b["year"] == 2026]
        assert set(kinds) == {"championship", "runner_up", "presidents_trophy", "division", "conference", "consolation"}
        assert len(body["banners"]) == 12
        won = {(a["label"], a["player_name"]) for a in body["individual_awards"] if a["year"] == 2026}
        assert any(name == "Sniper One" for _, name in won) and any(name == "Wall One" for _, name in won)
        assert all(name != "Blue Liner" for _, name in won), "the defenseman plays for the rival"
        assert room(security_users(), mine).status_code == 403
    finally:
        security_db.league_seasons.delete_many({"league_id": league})


def test_trophies_the_league_switched_off_are_not_shown_and_odd_requests_are_refused(private_team, security_db):
    league, owner, mine = private_team["league_id"], private_team["owner"], private_team["id"]
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"trophies_enabled": {"champion": False, "presidents_trophy": False, "division_winners": False}}})
    try:
        security_db.league_seasons.insert_one(snapshot(league, 2026, mine, str(ObjectId())))
        security_db.league_seasons.insert_one({"league_id": league, "season_year": 2024, "teams": [{"team_id": "someone-else", "team_name": "X", "awards": {}}]})
        body = room(owner, mine).json()
        kinds = {b["type"] for b in body["banners"]}
        assert kinds == {"runner_up", "conference", "consolation"}
        assert [s["year"] for s in body["seasons_played"]] == [2026], "a season without this team is skipped"
        assert room(owner, "not-an-object-id").status_code in (400, 403, 404)
        assert room(owner, str(ObjectId())).status_code in (403, 404)
    finally:
        security_db.league_seasons.delete_many({"league_id": league})
