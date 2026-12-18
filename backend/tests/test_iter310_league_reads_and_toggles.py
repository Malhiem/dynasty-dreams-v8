"""League reads and toggles: top performers, contract lookup, week projection, admin-managed teams, player valuation."""
import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _get(path, headers=None, **params):
    return requests.get(f"{API_URL}/api{path}", params=params, headers=headers or {}, timeout=20)


def _make_players(db, rows):
    ids = [str(db.players.insert_one({"name": f"TEST_iter310_{i}", "position": "C", "team": "TOR", **row}).inserted_id)
           for i, row in enumerate(rows)]
    return ids


def test_top_performers_ranks_rostered_players_by_live_points_and_hides_zero(private_team, security_db):
    owner, league_id, team_id = private_team["owner"], private_team["league_id"], private_team["id"]
    ids = _make_players(security_db, [
        {"live_fantasy_points": 4.567, "live_goals": 2, "live_assists": 1, "live_shots": 7},
        {"live_fantasy_points": 9.0, "is_goalie": True, "position": "G", "live_saves": 31, "live_wins": 1, "live_games": 1},
        {"live_fantasy_points": 0.0},
        {"live_fantasy_points": 50.0},  # not on any roster
    ])
    security_db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {"roster": ids[:3] + ["not-an-object-id"]}})
    try:
        body = _get(f"/leagues/{league_id}/top-performers", owner["headers"]).json()
        rows = body["performers"]
        assert [r["player_id"] for r in rows] == [ids[1], ids[0]]  # highest first, zero dropped, unrostered absent
        assert rows[0]["is_goalie"] and rows[0]["saves"] == 31 and rows[0]["wins"] == 1
        assert rows[1]["fpts"] == 4.57 and rows[1]["goals"] == 2 and rows[1]["shots"] == 7
        assert rows[0]["team_id"] == team_id and rows[0]["team_name"]
        assert len(_get(f"/leagues/{league_id}/top-performers", owner["headers"], limit=1).json()["performers"]) == 1
        assert len(_get(f"/leagues/{league_id}/top-performers", owner["headers"], limit=0).json()["performers"]) == 1  # never empty by accident
    finally:
        security_db.players.delete_many({"_id": {"$in": [ObjectId(i) for i in ids]}})


def test_top_performers_is_empty_for_a_league_with_nothing_on_rosters(private_team, security_db):
    security_db.teams.update_many({"league_id": private_team["league_id"]}, {"$set": {"roster": []}})
    body = _get(f"/leagues/{private_team['league_id']}/top-performers", private_team["owner"]["headers"]).json()
    assert body == {"league_id": private_team["league_id"], "performers": []}


def test_strangers_and_signed_out_callers_cannot_read_top_performers(private_team, security_users):
    url = f"/leagues/{private_team['league_id']}/top-performers"
    assert _get(url).status_code in (401, 403)
    assert _get(url, security_users()["headers"]).status_code in (403, 404)


def _contract(db, league_id, **extra):
    return str(db.contracts.insert_one({"league_id": league_id, "player_id": "p1", "aav": 3.5, "status": "active", **extra}).inserted_id)


def test_a_contract_can_be_read_by_league_members_only(private_team, security_users, security_db):
    contract_id = _contract(security_db, private_team["league_id"])
    try:
        mine = _get(f"/contracts/{contract_id}", private_team["owner"]["headers"])
        assert mine.status_code == 200 and mine.json()["_id"] == contract_id and mine.json()["aav"] == 3.5
        assert _get(f"/contracts/{contract_id}", security_users()["headers"]).status_code in (403, 404)
        assert _get(f"/contracts/{contract_id}").status_code == 401
        assert _get(f"/contracts/{ObjectId()}", private_team["owner"]["headers"]).status_code == 404
    finally:
        security_db.contracts.delete_one({"_id": ObjectId(contract_id)})


def test_week_projection_needs_membership_and_a_real_week(private_team, security_users):
    url = f"/matchups/{private_team['league_id']}/week-projection"
    assert _get(url, private_team["owner"]["headers"], week=0).status_code == 400
    assert _get(url, private_team["owner"]["headers"]).status_code == 422
    assert _get(url, week=1).status_code == 401
    assert _get(url, security_users()["headers"], week=1).status_code in (403, 404)
    ok = _get(url, private_team["owner"]["headers"], week=1)
    assert ok.status_code == 200, ok.text


def _toggle(headers, league_id, team_id, enabled):
    return requests.post(f"{API_URL}/api/leagues/{league_id}/teams/{team_id}/admin-managed",
                         json={"enabled": enabled}, headers=headers, timeout=20)


def test_the_commissioner_can_put_a_team_under_admin_management_and_back(private_team, security_db):
    owner, league_id, team_id = private_team["owner"], private_team["league_id"], private_team["id"]
    try:
        on = _toggle(owner["headers"], league_id, team_id, True)
        assert on.status_code == 200 and on.json()["admin_managed"] is True and on.json()["prior"] is False
        team = security_db.teams.find_one({"_id": ObjectId(team_id)})
        assert team["admin_managed"] is True and team["admin_managed_at"] and team["admin_managed_by"] == owner["id"]
        off = _toggle(owner["headers"], league_id, team_id, False)
        assert off.json()["prior"] is True
        team = security_db.teams.find_one({"_id": ObjectId(team_id)})
        assert team["admin_managed"] is False and team["admin_managed_at"] is None
        rows = list(security_db.admin_user_actions.find({"action": "team_admin_managed_toggle", "metadata.team_id": team_id}))
        assert len(rows) == 2 and {r["metadata"]["enabled"] for r in rows} == {True, False}
    finally:
        security_db.admin_user_actions.delete_many({"action": "team_admin_managed_toggle", "metadata.team_id": team_id})


def test_admin_management_refuses_strangers_unknown_teams_and_teams_from_other_leagues(private_team, security_users, security_db):
    owner, league_id, team_id = private_team["owner"], private_team["league_id"], private_team["id"]
    assert _toggle(security_users()["headers"], league_id, team_id, True).status_code == 403
    assert _toggle({}, league_id, team_id, True).status_code == 401
    assert _toggle(owner["headers"], str(ObjectId()), team_id, True).status_code == 404
    assert _toggle(owner["headers"], league_id, str(ObjectId()), True).status_code == 404
    foreign = security_db.teams.insert_one({"league_id": str(ObjectId()), "name": "elsewhere", "owner_id": None}).inserted_id
    try:
        response = _toggle(owner["headers"], league_id, str(foreign), True)
        assert response.status_code == 400
        assert not security_db.teams.find_one({"_id": foreign}).get("admin_managed")
    finally:
        security_db.teams.delete_one({"_id": foreign})
    assert not security_db.teams.find_one({"_id": ObjectId(team_id)}).get("admin_managed")


def test_valuing_a_player_is_for_staff_and_validates_its_input(security_users, security_db):
    admin = admin_headers()
    post = lambda body, headers: requests.post(f"{API_URL}/api/trade-analyzer/value-player", json=body, headers=headers, timeout=20)  # noqa: E731
    [pid] = _make_players(security_db, [{"live_fantasy_points": 1.0}])
    try:
        assert post({"player_id": pid}, {}).status_code == 401
        assert post({"player_id": pid}, security_users()["headers"]).status_code == 403
        assert post({}, admin).status_code == 400
        assert post({"player_id": "nope"}, admin).status_code == 400
        assert post({"player_id": str(ObjectId())}, admin).status_code == 404
        plain = post({"player_id": pid}, admin)
        assert plain.status_code == 200, plain.text
        with_unknown_league = post({"player_id": pid, "league_id": "not-a-league"}, admin)
        assert with_unknown_league.status_code == 200
        assert with_unknown_league.json() == plain.json()
    finally:
        security_db.players.delete_one({"_id": ObjectId(pid)})
