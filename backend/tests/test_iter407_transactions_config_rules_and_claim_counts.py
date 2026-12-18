"""Transactions configuration: who may change it, which settings are refused, and who sees a team's claim counts."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def config_url(league):
    return f"{API_URL}/api/leagues/{league}/transactions-config"


def put(user, league, body):
    return requests.put(config_url(league), headers=user["headers"], json=body, timeout=20)


def counts(user, team):
    return requests.get(f"{API_URL}/api/teams/{team}/claim-counts", headers=user["headers"], timeout=20)


def add_team(db, league, name, owner):
    return str(db.teams.insert_one({"league_id": league, "name": name, "owner_id": owner, "roster": []}).inserted_id)


def test_only_the_commissioner_changes_the_configuration_and_everyone_reads_a_complete_one(private_team, security_users):
    league, owner, manager = private_team["league_id"], private_team["owner"], security_users()
    assert requests.get(config_url(league), headers=owner["headers"], timeout=20).json()["claim_rules"]["pending_visibility"] == "user"
    assert put(owner, league, {"claim_rules": {"prevent_minors": True}}).json()["claim_rules"]["prevent_minors"] is True
    assert requests.get(config_url(league), headers=owner["headers"], timeout=20).json()["claim_rules"]["prevent_minors"] is True
    assert put(manager, league, {"claim_rules": {"prevent_minors": False}}).status_code == 403
    assert requests.get(config_url(league), headers=owner["headers"], timeout=20).json()["claim_rules"]["prevent_minors"] is True
    assert put(owner, str(ObjectId()), {}).status_code in (403, 404)
    assert put(owner, "not-an-object-id", {}).status_code in (400, 403, 404)


def test_a_manual_free_agent_order_may_only_name_teams_of_this_league(private_team, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    own = private_team["id"]
    refused = put(owner, league, {"free_agency": {"system_type": "manual_priority", "manual_priority_order": [own, "stranger-team"]}})
    assert refused.status_code == 400 and "stranger-team" in refused.json()["detail"]
    slot = {"starts_on": "2026-01-01", "ends_on": "2026-02-01", "team_order": [own, "another-stranger"]}
    refused = put(owner, league, {"free_agency": {"system_type": "manual_priority", "manual_priority_schedule": [slot]}})
    assert refused.status_code == 400 and "another-stranger" in refused.json()["detail"]
    slot["team_order"] = [own]
    accepted = put(owner, league, {"free_agency": {"system_type": "manual_priority", "manual_priority_order": [own], "manual_priority_schedule": [slot]}})
    assert accepted.status_code == 200 and accepted.json()["free_agency"]["manual_priority_order"] == [own]
    assert put(owner, league, {"free_agency": {"system_type": "open", "manual_priority_order": ["anything"]}}).status_code == 200
    assert security_db.audit_log.count_documents({"league_id": league, "action": "transactions_config_updated"}) >= 2


def test_waiver_claim_limits_and_manual_order_are_checked_when_waivers_are_on(private_team):
    league, owner = private_team["league_id"], private_team["owner"]
    own = private_team["id"]
    too_many_fa = put(owner, league, {"waiver": {"enabled": True, "claim_limits": {"total": 3, "fa": 5}}})
    assert too_many_fa.status_code == 400 and "Free Agency cap (5) exceeds Total cap (3)" in too_many_fa.json()["detail"]
    too_many_waivers = put(owner, league, {"waiver": {"enabled": True, "claim_limits": {"total": 3, "waivers": 4}}})
    assert too_many_waivers.status_code == 400 and "Waiver Wire cap (4) exceeds Total cap (3)" in too_many_waivers.json()["detail"]
    assert put(owner, league, {"waiver": {"enabled": True, "claim_limits": {"total": 5, "fa": 5, "waivers": 2}}}).status_code == 200
    assert put(owner, league, {"waiver": {"enabled": True, "claim_limits": {"fa": 9}}}).status_code == 200   # no total: nothing to exceed
    assert put(owner, league, {"waiver": {"enabled": False, "claim_limits": {"total": 1, "fa": 9}}}).status_code == 200   # waivers off: not checked
    unknown = put(owner, league, {"waiver": {"enabled": True, "priority_order": "manual", "manual_priority_order": [own, "ghost"]}})
    assert unknown.status_code == 400 and "ghost" in unknown.json()["detail"]
    assert put(owner, league, {"waiver": {"enabled": True, "priority_order": "manual", "manual_priority_order": [own]}}).status_code == 200
    assert put(owner, league, {"waiver": {"enabled": True, "priority_order": "random", "manual_priority_order": ["ghost"]}}).status_code == 200
    assert put(owner, league, {"waiver": {"enabled": True, "claim_limits": {"total": 0}}}).status_code == 422


def test_claim_counts_follow_the_pending_visibility_audience(private_team, security_users, security_db):
    league, owner, manager = private_team["league_id"], private_team["owner"], security_users()
    team = private_team["id"]
    other = add_team(security_db, league, "Other", manager["id"])
    season = "2025-2026"
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"season": season, "current_week": 2}})
    security_db.waiver_claims.insert_many([
        {"team_id": team, "season": season, "week": 2, "status": "pending"},
        {"team_id": team, "season": season, "week": 1, "status": "won"},
        {"team_id": team, "season": season, "week": 2, "status": "cancelled"},
        {"team_id": team, "season": "2024-2025", "week": 2, "status": "pending"},
    ])
    security_db.activity_feed.insert_one({"season": season, "week": 2, "event_type": "roster_add", "metadata": {"team_id": team}})
    try:
        put(owner, league, {"claim_rules": {"pending_visibility": "user"}, "claim_limits": {"season": {"total": 7}}})
        mine = counts(owner, team).json()
        assert mine["visible"] is True and mine["anonymous"] is False and mine["audience"] == "user"
        assert mine["season"] == {"total": 3, "fa": 1, "waivers": 2} and mine["week"] == {"total": 2, "fa": 1, "waivers": 1}
        assert mine["limits"]["season"]["total"] == 7
        hidden = counts(manager, team).json()
        assert hidden["visible"] is False and hidden["season"] == {"total": 0, "fa": 0, "waivers": 0} and hidden["limits"]["season"]["total"] == 7
        assert counts(manager, other).json()["visible"] is True

        put(owner, league, {"claim_rules": {"pending_visibility": "all_teams"}})
        assert counts(manager, team).json()["visible"] is True
        put(owner, league, {"claim_rules": {"pending_visibility": "league_admin"}})
        assert counts(manager, team).json()["visible"] is False and counts(owner, team).json()["visible"] is True

        put(owner, league, {"waiver": {"enabled": True, "pending_visibility": "all_teams_anonymous"}})
        seen = counts(manager, team).json()
        assert seen["visible"] is True and seen["anonymous"] is True and seen["audience"] == "all_teams_anonymous"
        assert counts(owner, team).json()["anonymous"] is False
        put(owner, league, {"waiver": {"enabled": True, "pending_visibility": "own"}})
        assert counts(manager, team).json()["visible"] is False
        put(owner, league, {"waiver": {"enabled": True, "pending_visibility": "league_admin"}})
        assert counts(manager, team).json()["visible"] is False
    finally:
        security_db.waiver_claims.delete_many({"team_id": team})
        security_db.activity_feed.delete_many({"metadata.team_id": team})


def test_claim_counts_report_a_missing_team_or_league(private_team, security_db):
    owner = private_team["owner"]
    assert counts(owner, "not-an-object-id").status_code in (400, 403, 404)
    assert counts(owner, str(ObjectId())).status_code in (403, 404)
    orphan = security_db.teams.insert_one({"league_id": str(ObjectId()), "name": "Orphan", "owner_id": owner["id"], "roster": []}).inserted_id
    try:
        assert counts(owner, str(orphan)).status_code in (403, 404)
    finally:
        security_db.teams.delete_one({"_id": orphan})
