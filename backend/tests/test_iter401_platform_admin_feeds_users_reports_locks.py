"""Platform admin screens: the commissioner action feed and its filters, the user directory, report resolution and trade-lock release."""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"headers": {"Authorization": f"Bearer {token}"}}


def get(user, path, **params):
    return requests.get(f"{API_URL}/api/admin/platform{path}", headers=user["headers"], params=params, timeout=30)


def post(user, path, **body):
    return requests.post(f"{API_URL}/api/admin/platform{path}", headers=user["headers"], json=body, timeout=30)


def test_the_commissioner_action_feed_filters_by_league_user_type_and_date(admin, security_db):
    tag = f"feed-{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    ids = security_db.activity_feed.insert_many([
        {"league_id": tag, "user_id": "u-1", "event_type": "lineup_override", "message": "recent", "created_at": now},
        {"league_id": tag, "user_id": "u-2", "event_type": "team_renamed", "message": "old", "created_at": now - timedelta(days=30)},
        {"league_id": tag, "user_id": "u-1", "event_type": "roster_add", "message": "not a commissioner action", "created_at": now},
    ]).inserted_ids
    try:
        everything = get(admin, "/commish-actions", league_id=tag).json()
        assert sorted(e["message"] for e in everything["entries"]) == ["old", "recent"], "only commissioner event types are listed"
        assert [e["message"] for e in get(admin, "/commish-actions", league_id=tag, user_id="u-2").json()["entries"]] == ["old"]
        assert [e["message"] for e in get(admin, "/commish-actions", league_id=tag, event_type="lineup_override").json()["entries"]] == ["recent"]
        week_ago = (now - timedelta(days=7)).isoformat()
        assert [e["message"] for e in get(admin, "/commish-actions", league_id=tag, since=week_ago).json()["entries"]] == ["recent"], "the since cutoff drops older actions"
        bad = get(admin, "/commish-actions", event_type="roster_add")
        assert bad.status_code == 400 and "whitelist" in bad.json()["detail"]
        assert get(admin, "/commish-actions", since="not a date").json()["detail"] == "since must be an ISO 8601 timestamp"
    finally:
        security_db.activity_feed.delete_many({"_id": {"$in": ids}})


def test_the_user_directory_searches_and_filters_by_status_and_role(admin, security_users, security_db):
    member = security_users()
    security_db.users.update_one({"_id": ObjectId(member["id"])}, {"$set": {"status": "suspended"}})
    found = get(admin, "/users", q=member["username"]).json()
    assert [u["username"] for u in found["users"]] == [member["username"]] and found["total"] == 1 and found["users"][0]["status"] == "suspended"
    assert [u["id"] for u in get(admin, "/users", q=member["username"], status="suspended").json()["users"]] == [member["id"]]
    assert get(admin, "/users", q=member["username"], status="banned").json()["users"] == []
    assert get(admin, "/users", q=member["username"], role="admin").json()["users"] == []
    assert [u["id"] for u in get(admin, "/users", q=member["username"], role="user", limit=1, skip=0).json()["users"]] == [member["id"]]
    assert get(admin, "/users", status="nonsense").status_code == 422 and get(admin, "/users", role="nonsense").status_code == 422
    assert get(member, "/users").status_code == 403


def test_a_report_is_resolved_once_with_a_valid_action_and_a_clear_reason_when_it_cannot_be(admin, security_users, security_db):
    reporter = security_users()
    report = security_db.user_reports.insert_one({"reporter_id": reporter["id"], "reported_user_id": "x", "status": "open", "reason": "spam"}).inserted_id
    rid = str(report)
    try:
        assert post(admin, "/reports/not-an-id/resolve", action="resolved").json()["detail"] == "Invalid report id"
        assert post(admin, f"/reports/{rid}/resolve", action="deleted").json()["detail"] == "action must be resolved|dismissed"
        assert post(admin, f"/reports/{rid}/resolve", action="resolved", applied_action="exile").json()["detail"] == "invalid applied_action"
        assert security_db.user_reports.find_one({"_id": report})["status"] == "open"
        done = post(admin, f"/reports/{rid}/resolve", action="dismissed", note="  not abuse  " + "x" * 2000, applied_action="warning")
        assert done.json() == {"ok": True, "report_id": rid, "status": "dismissed"}
        saved = security_db.user_reports.find_one({"_id": report})
        assert saved["status"] == "dismissed" and saved["resolution_action"] == "warning" and saved["resolution_note"].startswith("not abuse") and len(saved["resolution_note"]) == 1000
        again = post(admin, f"/reports/{rid}/resolve", action="resolved")
        assert again.status_code == 404 and "already resolved" in again.json()["detail"]
        assert post(reporter, f"/reports/{rid}/resolve", action="resolved").status_code == 403
    finally:
        security_db.user_reports.delete_one({"_id": report})


def test_trade_locks_list_with_owner_emails_and_are_released_once(admin, security_users, security_db):
    member = security_users()
    lock = security_db.trade_locks.insert_one({"user_ids": [member["id"], "not-an-object-id"], "league_id": "L", "reason": "collusion review", "active": True, "locked_at": datetime.now(timezone.utc).isoformat()}).inserted_id
    lid = str(lock)
    try:
        row = next(l for l in get(admin, "/pairs/locks").json()["locks"] if l["lock_id"] == lid)
        assert member["email"] in row["emails"] and "not-an-object-id" in row["emails"] and row["reason"] == "collusion review"
        assert delete(admin, "/pairs/locks/garbage").json()["detail"] == "Invalid lock_id"
        assert delete(admin, f"/pairs/locks/{lid}").status_code == 200
        saved = security_db.trade_locks.find_one({"_id": lock})
        assert saved["active"] is False and saved["released_by_email"] == ADMIN["email"]
        assert lid not in [l["lock_id"] for l in get(admin, "/pairs/locks").json()["locks"]]
        assert lid in [l["lock_id"] for l in get(admin, "/pairs/locks", active_only="false").json()["locks"]]
        assert delete(admin, f"/pairs/locks/{lid}").status_code == 404, "an already released lock cannot be released again"
        assert delete(member, f"/pairs/locks/{lid}").status_code == 403
    finally:
        security_db.trade_locks.delete_one({"_id": lock})


def delete(user, path):
    return requests.delete(f"{API_URL}/api/admin/platform{path}", headers=user["headers"], timeout=30)
