"""The waiver priority page: reverse standings, a commissioner-set manual order, and the stable random order."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def priority(user, league):
    return requests.get(f"{API_URL}/api/leagues/{league}/waiver-priority", headers=user["headers"], timeout=20)


def set_waiver(db, league, **waiver):
    db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"transactions_config": {"waiver": {"enabled": True, **waiver}}}})


def only_fixture_team(db, private_team):
    """A new league also gets the commissioner a starter team; keep just the fixture's team."""
    db.teams.delete_many({"league_id": private_team["league_id"], "_id": {"$ne": ObjectId(private_team["id"])}})


def add_team(db, league, name, owner, wins, points):
    return str(db.teams.insert_one({"league_id": league, "name": name, "owner_id": owner, "roster": [], "wins": wins, "points_for": points}).inserted_id)


def test_reverse_standings_puts_the_weakest_team_first_and_tells_each_manager_their_own_rank(private_team, security_users, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    manager = security_users()
    only_fixture_team(security_db, private_team)
    security_db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"wins": 9, "points_for": 500.0, "name": "Top"}})
    low = add_team(security_db, league, "Bottom", manager["id"], 1, 100.0)
    mid = add_team(security_db, league, "Middle", "someone", 5, 300.0)
    tied = add_team(security_db, league, "Middle But Fewer Points", "someone-else", 5, 250.0)
    set_waiver(security_db, league, priority_order="reverse_standings")
    body = priority(manager, league).json()
    assert [row["team_name"] for row in body["order"]] == ["Bottom", "Middle But Fewer Points", "Middle", "Top"] and [row["rank"] for row in body["order"]] == [1, 2, 3, 4]
    assert body["my_rank"] == 1 and body["my_team_id"] == low and body["total_teams"] == 4 and body["enabled"] is True and body["priority_order"] == "reverse_standings"
    assert priority(owner, league).json()["my_rank"] == 4
    set_waiver(security_db, league, priority_order="reverse_standings_serpentine")
    assert [r["team_id"] for r in priority(manager, league).json()["order"]][:2] == [low, tied]
    assert mid in [r["team_id"] for r in priority(manager, league).json()["order"]]


def test_a_manual_order_is_followed_and_teams_left_out_of_it_go_to_the_back(private_team, security_users, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    manager = security_users()
    only_fixture_team(security_db, private_team)
    other = add_team(security_db, league, "Other", manager["id"], 0, 0.0)
    third = add_team(security_db, league, "Third", "x", 0, 0.0)
    set_waiver(security_db, league, priority_order="manual", manual_priority_order=[other])
    order = [r["team_id"] for r in priority(owner, league).json()["order"]]
    assert order[0] == other and set(order) == {other, third, private_team["id"]} and len(order) == 3
    assert priority(manager, league).json()["my_rank"] == 1


def test_the_random_order_is_the_same_on_every_refresh_and_a_missing_league_is_reported(private_team, security_users, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    only_fixture_team(security_db, private_team)
    for n in range(5):
        add_team(security_db, league, f"Team {n}", f"o{n}", 0, 0.0)
    set_waiver(security_db, league, priority_order="random")
    first = priority(owner, league).json()
    assert [r["team_id"] for r in first["order"]] == [r["team_id"] for r in priority(owner, league).json()["order"]] and first["my_rank"] in range(1, 7)
    assert priority(owner, "not-an-object-id").status_code in (400, 403, 404)
    assert priority(owner, str(ObjectId())).status_code in (403, 404)
