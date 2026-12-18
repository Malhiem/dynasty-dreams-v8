"""Bulk team invites, the staff waiver pass and the staff status-flag sweep."""
import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _bulk(headers, league_id, rows):
    return requests.post(f"{API_URL}/api/leagues/{league_id}/pending-team-invites/bulk", json={"rows": rows}, headers=headers, timeout=30)


def test_bulk_invites_attach_an_email_to_each_team_and_report_the_bad_rows(private_team, security_db):
    owner, league_id, team_id = private_team["owner"], private_team["league_id"], private_team["id"]
    rows = [
        {"team_id": team_id, "email": "Invitee@Example.com"},
        {"team_id": team_id, "email": "not-an-email"},
        {"team_id": str(ObjectId()), "email": "ghost@example.com"},
        {"team_id": "garbage", "email": "ghost2@example.com"},
        {"team_id": str(security_db.teams.insert_one({"league_id": str(ObjectId()), "name": "other"}).inserted_id), "email": "other@example.com"},
    ]
    try:
        response = _bulk(owner["headers"], league_id, rows)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["sent"] == 1
        assert {(e["error"]) for e in body["errors"]} == {"invalid_email", "team_not_found"}
        assert len(body["errors"]) == 4  # the team from another league is "not found" here too
        assert security_db.teams.find_one({"_id": ObjectId(team_id)})["invite_email"] == "invitee@example.com"
        invite = security_db.league_invites.find_one({"league_id": league_id, "email": "invitee@example.com"})
        assert invite["team_id"] == team_id and invite["invited_by"] == owner["id"] and invite["invite_url"].endswith(f"/join/{invite['invite_code']}")
        # sending again updates the same invite instead of adding a second one
        assert _bulk(owner["headers"], league_id, rows[:1]).json()["sent"] == 1
        assert security_db.league_invites.count_documents({"league_id": league_id, "email": "invitee@example.com"}) == 1
        assert _bulk(owner["headers"], league_id, []).json() == {"sent": 0, "errors": []}
    finally:
        security_db.league_invites.delete_many({"league_id": league_id})
        security_db.teams.delete_many({"name": "other"})


def test_only_the_commissioner_may_send_bulk_invites(private_team, security_users, security_db):
    league_id = private_team["league_id"]
    rows = [{"team_id": private_team["id"], "email": "x@example.com"}]
    assert _bulk({}, league_id, rows).status_code == 401
    assert _bulk(security_users()["headers"], league_id, rows).status_code in (403, 404)
    assert _bulk(private_team["owner"]["headers"], str(ObjectId()), rows).status_code in (403, 404)
    assert security_db.league_invites.count_documents({"league_id": league_id}) == 0
    assert "invite_email" not in security_db.teams.find_one({"_id": ObjectId(private_team["id"])})


def test_the_waiver_pass_and_the_status_sweep_are_for_site_admins_only(private_team, security_users):
    commissioner = private_team["owner"]["headers"]
    for url in ("/api/waivers/process-due", "/api/players/sync-status-flags"):
        params = {"league_id": private_team["league_id"]}
        assert requests.post(f"{API_URL}{url}", params=params, timeout=20).status_code == 401
        assert requests.post(f"{API_URL}{url}", params=params, headers=commissioner, timeout=20).status_code == 403
        assert requests.post(f"{API_URL}{url}", params=params, headers=security_users()["headers"], timeout=20).status_code == 403


def test_an_admin_can_run_a_waiver_pass_for_a_league_with_no_claims(private_team):
    response = requests.post(f"{API_URL}/api/waivers/process-due", params={"league_id": private_team["league_id"]}, headers=admin_headers(), timeout=60)
    assert response.status_code == 200, response.text
    assert isinstance(response.json(), dict)


def test_the_status_sweep_runs_for_one_league_and_for_everyone(private_team, security_db):
    admin = admin_headers()
    pid = str(security_db.players.insert_one({"name": "TEST_iter311_sweep", "position": "C", "team": "TOR"}).inserted_id)
    security_db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"roster": [pid]}})
    try:
        league = requests.post(f"{API_URL}/api/players/sync-status-flags", params={"league_id": private_team["league_id"]}, headers=admin, timeout=120)
        assert league.status_code == 200, league.text
        everyone = requests.post(f"{API_URL}/api/players/sync-status-flags", headers=admin, timeout=300)
        assert everyone.status_code == 200, everyone.text
        assert isinstance(league.json(), dict) and isinstance(everyone.json(), dict)
    finally:
        security_db.players.delete_one({"_id": ObjectId(pid)})
        security_db.player_status_snapshots.delete_many({"player_id": pid})
