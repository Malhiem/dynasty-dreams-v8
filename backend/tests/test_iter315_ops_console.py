"""Commissioner ops console: summary counters, violations, owner notices, force-fix and the audit log."""
import csv
import io
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _url(league_id, path):
    return f"{API_URL}/api/leagues/{league_id}/{path}"


def _over_cap_and_flagged(db, private_team):
    league_id, team_id = private_team["league_id"], private_team["id"]
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"salary_cap_enabled": True, "salary_cap": 80_000_000}})
    db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {
        "salary_used": 91_500_000,
        "lineup": {"p-ir": {"section": "ir", "flagged": True, "flag_code": "healthy_on_ir", "flag_message": "Healthy player on IR"},
                   "p-other": {"section": "forward", "flagged": True, "flag_code": "wrong_position"},
                   "p-fine": {"section": "bench"}, "p-str": "not-a-dict"}}})
    return team_id


def test_the_ops_summary_counts_open_work_and_the_trade_deadline(private_team, security_db):
    league_id = private_team["league_id"]
    _over_cap_and_flagged(security_db, private_team)
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    security_db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"trade_deadline_at": soon}})
    security_db.waiver_claims.insert_many([{"league_id": league_id, "status": "pending", "team_name": "T", "player_name": "P", "bid_amount": 3,
                                            "processes_at": soon} for _ in range(2)] + [{"league_id": league_id, "status": "processed"}])
    security_db.trades.insert_many([{"league_id": league_id, "status": "pending"},
                                    {"league_id": league_id, "status": "vetoed", "vetoed_at": soon, "votes": {"veto": 3}, "proposer_team_name": "A"}])
    try:
        body = requests.get(_url(league_id, "ops-summary"), headers=private_team["owner"]["headers"], timeout=20).json()
        assert body["counters"] == {"pending_waivers": 2, "pending_trades": 1, "vetoed_trades": 1, "teams_with_violations": 1}
        assert body["trade_deadline"]["passed"] is False and 0 < body["trade_deadline"]["ms_remaining"] <= 2 * 86400 * 1000
        assert body["recent_vetoes"][0]["veto_count"] == 3 and len(body["recent_waivers"]) == 2
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        security_db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"trade_deadline_at": past}})
        passed = requests.get(_url(league_id, "ops-summary"), headers=private_team["owner"]["headers"], timeout=20).json()["trade_deadline"]
        assert passed["passed"] is True and passed["ms_remaining"] == 0
        security_db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"trade_deadline_at": "garbage"}})
        odd = requests.get(_url(league_id, "ops-summary"), headers=private_team["owner"]["headers"], timeout=20).json()["trade_deadline"]
        assert odd == {"iso": "garbage", "passed": False, "ms_remaining": None}
    finally:
        security_db.waiver_claims.delete_many({"league_id": league_id})
        security_db.trades.delete_many({"league_id": league_id})


def test_every_ops_route_is_for_the_commissioner_only(private_team, security_users):
    league_id = private_team["league_id"]
    stranger = security_users()["headers"]
    routes = [("get", "ops-summary"), ("get", "ops-violations"), ("post", "ops-violations/notify"),
              ("post", "ops-violations/force-fix"), ("get", "ops-audit-log")]
    for method, path in routes:
        call = getattr(requests, method)
        assert call(_url(league_id, path), timeout=20).status_code == 401, path
        assert call(_url(league_id, path), headers=stranger, timeout=20).status_code in (403, 404), path
        assert call(_url(str(ObjectId()), path), headers=private_team["owner"]["headers"], timeout=20).status_code in (403, 404), path


def test_violations_list_cap_breaches_and_flagged_lineup_spots_per_team(private_team, security_db):
    team_id = _over_cap_and_flagged(security_db, private_team)
    body = requests.get(_url(private_team["league_id"], "ops-violations"), headers=private_team["owner"]["headers"], timeout=20).json()
    team = next(t for t in body["teams"] if t["team_id"] == team_id)
    codes = {v["code"] for v in team["violations"]}
    assert codes == {"cap_over", "healthy_on_ir", "wrong_position"}
    cap = next(v for v in team["violations"] if v["code"] == "cap_over")
    assert cap["delta"] == 11_500_000 and "$91.50M / $80.0M" in cap["message"]
    other = next(v for v in team["violations"] if v["code"] == "wrong_position")
    assert other["severity"] == "warning" and other["spot"] == "p-other" and "p-other" in other["message"]
    assert team["cap_total"] == 80_000_000
    # a clean team is not listed
    security_db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {"salary_used": 1, "lineup": {}}})
    clean = requests.get(_url(private_team["league_id"], "ops-violations"), headers=private_team["owner"]["headers"], timeout=20).json()
    assert team_id not in {t["team_id"] for t in clean["teams"]}


def test_notify_sends_one_notice_per_violating_team_with_an_owner(private_team, security_db):
    team_id = _over_cap_and_flagged(security_db, private_team)
    owner = private_team["owner"]
    ownerless = security_db.teams.insert_one({"league_id": private_team["league_id"], "name": "Orphan", "owner_id": None, "salary_used": 99_000_000}).inserted_id
    try:
        response = requests.post(_url(private_team["league_id"], "ops-violations/notify"), headers=owner["headers"], timeout=20)
        assert response.status_code == 200, response.text
        assert response.json() == {"notified": 1}
        notice = security_db.notifications.find_one({"user_id": owner["id"], "type": "roster_violation"})
        assert notice and "Salary cap over by $11.50M" in notice["message"] and "Healthy player on IR" in notice["message"]
    finally:
        security_db.teams.delete_one({"_id": ownerless})
        security_db.notifications.delete_many({"user_id": owner["id"]})


def test_force_fix_moves_healthy_players_off_ir_and_reports_what_it_cannot_fix(private_team, security_db):
    team_id = _over_cap_and_flagged(security_db, private_team)
    league_id = private_team["league_id"]
    try:
        response = requests.post(_url(league_id, "ops-violations/force-fix"), headers=private_team["owner"]["headers"], timeout=20)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["fixed_count"] == 1 and body["fixes"][0]["spot"] == "p-ir" and body["fixes"][0]["action"] == "moved_to_bench"
        assert {s["code"] for s in body["skipped"]} == {"wrong_position", "cap_over"} and body["skipped_count"] == 2
        lineup = security_db.teams.find_one({"_id": ObjectId(team_id)})["lineup"]
        assert lineup["p-ir"] == {"section": "bench"}  # flag fields are cleared
        assert lineup["p-other"]["flagged"] is True  # not auto-fixable → untouched
        assert security_db.activity_feed.find_one({"league_id": league_id, "event_type": "ops_force_fix"})
        again = requests.post(_url(league_id, "ops-violations/force-fix"), headers=private_team["owner"]["headers"], timeout=20).json()
        assert again["fixed_count"] == 0
    finally:
        security_db.activity_feed.delete_many({"league_id": league_id, "event_type": "ops_force_fix"})


def test_audit_log_filters_attributes_and_exports_csv(private_team, security_db):
    league_id, owner = private_team["league_id"], private_team["owner"]
    base = datetime.now(timezone.utc)
    security_db.activity_feed.insert_many([
        {"league_id": league_id, "event_type": "trade", "message": "Trade done", "user_id": owner["id"], "created_at": base, "metadata": {"a": 1}},
        {"league_id": league_id, "event_type": "waiver", "message": "Claim, with comma", "created_at": base - timedelta(minutes=1)},
        {"league_id": league_id, "event_type": "waiver", "message": "Old claim", "user_id": "not-an-object-id", "created_at": base - timedelta(minutes=2)},
    ])
    h = owner["headers"]
    try:
        body = requests.get(_url(league_id, "ops-audit-log"), headers=h, timeout=20).json()
        assert [e["event_type"] for e in body["entries"]] == ["trade", "waiver", "waiver"]  # newest first
        first = body["entries"][0]
        assert first["user_email"] == owner["email"] and first["user_name"] and first["metadata"] == {"a": 1}
        assert body["entries"][1]["user_name"] is None and body["entries"][2]["user_email"] is None
        only = requests.get(_url(league_id, "ops-audit-log"), params={"event_types": " waiver , "}, headers=h, timeout=20).json()
        assert {e["event_type"] for e in only["entries"]} == {"waiver"}
        assert requests.get(_url(league_id, "ops-audit-log"), params={"limit": 1}, headers=h, timeout=20).json()["limit"] == 1
        assert requests.get(_url(league_id, "ops-audit-log"), params={"limit": 5000}, headers=h, timeout=20).json()["limit"] == 100
        export = requests.get(_url(league_id, "ops-audit-log"), params={"format": "CSV"}, headers=h, timeout=20)
        assert export.headers["content-type"].startswith("text/csv") and "attachment; filename=\"audit-log-" in export.headers["content-disposition"]
        rows = list(csv.reader(io.StringIO(export.text)))
        assert rows[0] == ["created_at", "event_type", "user_name", "user_email", "message", "metadata_json"]
        assert rows[1][1] == "trade" and rows[1][3] == owner["email"] and rows[1][5] == '{"a":1}'
        assert rows[2][4] == "Claim, with comma"
    finally:
        security_db.activity_feed.delete_many({"league_id": league_id})
