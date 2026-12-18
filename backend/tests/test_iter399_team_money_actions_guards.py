"""Team buyouts, buyout reversal and retention forgiveness: who may do them, and what is refused before any money moves."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, user, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=user["headers"], timeout=20, **kw)


@pytest.fixture()
def club(private_team, security_users, security_db):
    manager = security_users()
    team = str(security_db.teams.insert_one({"league_id": private_team["league_id"], "name": "Manager Club", "owner_id": manager["id"], "owner_name": manager["username"], "roster": [], "dead_cap_schedule": []}).inserted_id)
    player = security_db.players.insert_one({"name": f"TEST_buyout_{uuid.uuid4().hex[:6]}", "position": "C", "contract": {"aav": 3_000_000, "yearsRemaining": 3}}).inserted_id
    yield {"commissioner": private_team["owner"], "manager": manager, "team": team, "league": private_team["league_id"], "player": str(player), "other_team": private_team["id"]}
    security_db.players.delete_one({"_id": player})


def enable(db, league, value=True):
    db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"contract_buyouts_enabled": value}})


def test_a_buyout_is_refused_until_the_league_allows_it_and_only_for_a_rostered_player_with_money_left(club, security_db):
    manager, commissioner, team, player = club["manager"], club["commissioner"], club["team"], club["player"]
    body = {}
    assert "not enabled" in call("POST", f"/teams/{team}/players/{player}/buyout", manager, json=body).json()["detail"]
    enable(security_db, club["league"])
    assert call("POST", f"/teams/{team}/players/{player}/buyout", manager, json=body).json()["detail"] == "Player not on this team's roster"
    assert call("POST", f"/teams/{club['other_team']}/players/{player}/buyout", manager, json=body).status_code == 403, "a manager cannot buy out another team's player"
    security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"roster": [player, str(ObjectId())]}})
    missing_player = str(ObjectId())
    security_db.teams.update_one({"_id": ObjectId(team)}, {"$addToSet": {"roster": missing_player}})
    assert call("POST", f"/teams/{team}/players/{missing_player}/buyout", commissioner, json=body).json()["detail"] == "Player not found"
    security_db.players.update_one({"_id": ObjectId(player)}, {"$set": {"contract": {"aav": 0, "yearsRemaining": 2}}})
    broke = call("POST", f"/teams/{team}/players/{player}/buyout", manager, json=body)
    assert broke.status_code == 400 and "no remaining contract" in broke.json()["detail"]
    assert security_db.teams.find_one({"_id": ObjectId(team)})["dead_cap_schedule"] == [] and player in security_db.teams.find_one({"_id": ObjectId(team)})["roster"]
    security_db.players.update_one({"_id": ObjectId(player)}, {"$set": {"contract": {"aav": 3_000_000, "yearsRemaining": 3}}})
    security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"dead_cap_schedule": [{"player_id": player, "source": "buyout"}]}})
    assert call("POST", f"/teams/{team}/players/{player}/buyout", manager, json=body).json()["detail"] == "This player has already been bought out"


def test_only_the_commissioner_reverses_a_buyout_or_forgives_a_retention_charge_and_there_must_be_one_to_undo(club, security_db):
    manager, commissioner, team, player = club["manager"], club["commissioner"], club["team"], club["player"]
    assert call("DELETE", f"/teams/{team}/buyouts/{player}", manager).json()["detail"] == "Only the commissioner may reverse buyouts"
    assert call("DELETE", f"/teams/{team}/dead-cap/retention/{player}", manager).json()["detail"] == "Only the commissioner may cancel retention charges"
    assert call("DELETE", f"/teams/{team}/buyouts/{player}", commissioner).json()["detail"] == "No active buyout found for this player"
    assert call("DELETE", f"/teams/{team}/dead-cap/retention/{player}", commissioner).json()["detail"] == "No active retention found for this player"
    security_db.teams.update_one({"_id": ObjectId(team)}, {"$set": {"dead_cap_schedule": [{"player_id": player, "source": "buyout", "season_year": 2026, "amount": 1}, {"player_id": "other", "source": "buyout"}]}})
    assert call("DELETE", f"/teams/{team}/buyouts/{player}", commissioner).status_code == 200
    saved = security_db.teams.find_one({"_id": ObjectId(team)})
    assert [e["player_id"] for e in saved["dead_cap_schedule"]] == ["other"] and player in saved["roster"], "the player returns to the roster and other entries stay"


@pytest.mark.parametrize("method,path", [
    ("POST", "/teams/{t}/players/{p}/buyout"), ("DELETE", "/teams/{t}/buyouts/{p}"), ("DELETE", "/teams/{t}/dead-cap/retention/{p}"),
    ("PUT", "/teams/{t}"), ("PATCH", "/teams/{t}/auto-pick-preference"), ("DELETE", "/teams/{t}/logo"), ("GET", "/teams/{t}"),
    ("GET", "/teams/{t}/dead-cap-schedule"), ("GET", "/teams/{t}/depth-projections"), ("GET", "/teams/{t}/depth-lineup"), ("GET", "/teams/{t}/roster-truncated"),
])
def test_unknown_teams_are_reported_as_missing_not_as_a_server_error(club, method, path):
    answer = call(method, path.format(t=str(ObjectId()), p=club["player"]), club["commissioner"], json={"auto_pick_preference": "best_available"} if method in ("PATCH", "PUT", "POST") else None)
    assert answer.status_code in (403, 404), answer.text
