"""Forgiving a retained-salary charge: who may do it, what it removes, what it keeps for audit."""
from datetime import datetime, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _season(db, league_id):
    league = db.leagues.find_one({"_id": ObjectId(league_id)})
    return int(league.get("current_season_year") or datetime.now(timezone.utc).year)


def _delete(headers, team_id, player_id):
    return requests.delete(f"{API_URL}/api/teams/{team_id}/dead-cap/retention/{player_id}", headers=headers, timeout=30)


def _retain(db, team_id, league_id, player_id, amount=500000.0):
    year = _season(db, league_id)
    db.salary_retentions.insert_one({"league_id": league_id, "retainer_team_id": team_id, "player_id": player_id,
                                     "amount": amount, "season_year": year})
    db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {
        "dead_cap_schedule": [{"source": "retention", "player_id": player_id, "year": year, "amount": amount},
                              {"source": "buyout", "player_id": "other", "year": year, "amount": 1.0}]}})


def test_the_commissioner_can_forgive_a_retention_and_the_history_is_kept(private_team, security_db):
    owner, league_id, team_id = private_team["owner"], private_team["league_id"], private_team["id"]
    pid = str(ObjectId())
    _retain(security_db, team_id, league_id, pid)
    try:
        response = _delete(owner["headers"], team_id, pid)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["cancelled_count"] == 1 and body["player_id"] == pid and body["reversed"] is True
        row = security_db.salary_retentions.find_one({"retainer_team_id": team_id, "player_id": pid})
        assert row["status"] == "cancelled" and row["cancelled_by"] == owner["id"] and row["cancelled_at"]
        assert row["amount"] == 500000.0  # the amount stays on record
        schedule = security_db.teams.find_one({"_id": ObjectId(team_id)})["dead_cap_schedule"]
        assert [s["source"] for s in schedule] == ["buyout"]  # only the retention entry is removed
        audit = security_db.audit_log.find_one({"team_id": team_id, "action": "retention_forgiven"})
        assert audit["player_id"] == pid and audit["amount"] == 500000.0 and audit["user_id"] == owner["id"]
        # forgiving twice finds nothing active
        assert _delete(owner["headers"], team_id, pid).status_code == 404
    finally:
        security_db.salary_retentions.delete_many({"retainer_team_id": team_id})
        security_db.audit_log.delete_many({"team_id": team_id})


def test_a_legacy_schedule_only_retention_can_also_be_forgiven(private_team, security_db):
    team_id, league_id, pid = private_team["id"], private_team["league_id"], str(ObjectId())
    year = _season(security_db, league_id)
    security_db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {"dead_cap_schedule": [
        {"source": "retention", "player_id": pid, "year": year, "amount": 250000.0}]}})
    try:
        response = _delete(private_team["owner"]["headers"], team_id, pid)
        assert response.status_code == 200, response.text
        assert security_db.teams.find_one({"_id": ObjectId(team_id)})["dead_cap_schedule"] == []
        assert security_db.salary_retentions.find_one({"retainer_team_id": team_id, "player_id": pid})["status"] == "cancelled"
    finally:
        security_db.salary_retentions.delete_many({"retainer_team_id": team_id})
        security_db.audit_log.delete_many({"team_id": team_id})


def test_only_the_commissioner_can_forgive_and_unknown_things_are_not_found(private_team, security_users, security_db):
    team_id, league_id, pid = private_team["id"], private_team["league_id"], str(ObjectId())
    _retain(security_db, team_id, league_id, pid)
    try:
        assert _delete({}, team_id, pid).status_code == 401
        assert _delete(security_users()["headers"], team_id, pid).status_code == 403
        assert _delete(private_team["owner"]["headers"], str(ObjectId()), pid).status_code == 404
        assert _delete(private_team["owner"]["headers"], team_id, str(ObjectId())).status_code == 404
        assert "status" not in security_db.salary_retentions.find_one({"retainer_team_id": team_id, "player_id": pid})
    finally:
        security_db.salary_retentions.delete_many({"retainer_team_id": team_id})
