"""Archived drafts in the platform admin: listing with a purge countdown, purge and restore with their audit trail, and the refusals."""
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
    return {"Authorization": f"Bearer {token}"}


def call(method, headers, path, **kwargs):
    return requests.request(method, f"{API_URL}/api/admin/drafts/{path}", headers=headers, timeout=30, **kwargs)


def archived(db, name, days_ago=None, **fields):
    doc = {"name": name, "status": "archived", "league_id": str(ObjectId()), "league_name": "Archive League", "draft_type": "snake", "total_rounds": 5,
           "archived_by": "commissioner-1", "team_map": {"x": 1}, "picks": [1, 2], **fields}
    if days_ago is not None:
        doc["archived_at"] = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return str(db.drafts.insert_one(doc).inserted_id)


def test_the_archive_lists_every_archived_draft_newest_first_with_days_left_before_automatic_purge(admin, security_db):
    tag = uuid.uuid4().hex[:6]
    old = archived(security_db, f"Old {tag}", days_ago=14)
    recent = archived(security_db, f"Recent {tag}", days_ago=2)
    overdue = archived(security_db, f"Overdue {tag}", days_ago=40)
    undated = archived(security_db, f"Undated {tag}")
    broken = archived(security_db, f"Broken {tag}", archived_at="last tuesday")
    unnamed = str(security_db.drafts.insert_one({"status": "archived", "archived_at": datetime.now(timezone.utc).isoformat()}).inserted_id)
    live = str(security_db.drafts.insert_one({"name": f"Live {tag}", "status": "scheduled"}).inserted_id)
    ids = [old, recent, overdue, undated, broken, unnamed, live]
    try:
        body = call("GET", admin, "archived").json()
        rows = {r["id"]: r for r in body["drafts"]}
        assert live not in rows and body["count"] == len(body["drafts"])
        assert (rows[recent]["days_until_purge"], rows[old]["days_until_purge"], rows[overdue]["days_until_purge"]) == (13, 1, 0)
        assert rows[undated]["days_until_purge"] is None and rows[broken]["days_until_purge"] is None
        assert rows[unnamed]["name"] == "Untitled Draft"
        assert {"team_map", "picks"}.isdisjoint(rows[old]) and rows[old]["total_rounds"] == 5 and rows[old]["archived_by"] == "commissioner-1"
        order = [r["id"] for r in body["drafts"] if r["id"] in (recent, old, overdue)]
        assert order == [recent, old, overdue], "newest archive first"
    finally:
        security_db.drafts.delete_many({"_id": {"$in": [ObjectId(i) for i in ids]}})


def test_an_archived_draft_can_be_restored_to_scheduled_and_the_restore_is_audited(admin, security_db):
    draft = archived(security_db, "Restore me", days_ago=3)
    try:
        assert call("POST", admin, f"{draft}/restore").json() == {"draft_id": draft, "status": "scheduled"}
        restored = security_db.drafts.find_one({"_id": ObjectId(draft)})
        assert restored["status"] == "scheduled" and "archived_at" not in restored and "archived_by" not in restored
        row = security_db.admin_user_actions.find_one({"metadata.draft_id": draft, "action": "draft_restore"})
        assert row["prior_state"]["status"] == "archived" and row["metadata"]["draft_name"] == "Restore me" and row["mocked"] is False
        again = call("POST", admin, f"{draft}/restore")
        assert again.status_code == 404, "a draft that is no longer archived cannot be restored again"
        assert call("POST", admin, f"{ObjectId()}/restore").status_code == 404
        assert call("POST", admin, "not-an-id/restore").status_code == 400
    finally:
        security_db.drafts.delete_one({"_id": ObjectId(draft)})
        security_db.admin_user_actions.delete_many({"metadata.draft_id": draft})


def test_purging_deletes_only_archived_drafts_and_records_who_did_it_with_a_snapshot(admin, security_db):
    commissioner = str(ObjectId())
    league = str(security_db.leagues.insert_one({"name": "Purge League", "commissioner_id": commissioner}).inserted_id)
    draft = archived(security_db, "Purge me", days_ago=1, league_id=league)
    scheduled = str(security_db.drafts.insert_one({"name": "Keep me", "status": "scheduled"}).inserted_id)
    try:
        refused = call("POST", admin, f"{scheduled}/purge")
        assert refused.status_code == 400 and "Only archived drafts" in refused.json()["detail"]
        assert call("POST", admin, f"{ObjectId()}/purge").status_code == 404
        assert call("POST", admin, "nope/purge").status_code == 400
        assert call("POST", admin, f"{draft}/purge").json() == {"draft_id": draft, "status": "purged"}
        assert security_db.drafts.find_one({"_id": ObjectId(draft)}) is None and security_db.drafts.find_one({"_id": ObjectId(scheduled)})
        row = security_db.admin_user_actions.find_one({"metadata.draft_id": draft, "action": "draft_purge"})
        assert row["target_user_id"] == commissioner and row["admin_email"] == ADMIN["email"] and row["metadata"]["total_rounds"] == 5 and row["prior_state"] == {"status": "archived"}
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(league)})
        security_db.drafts.delete_many({"_id": {"$in": [ObjectId(draft), ObjectId(scheduled)]}})
        security_db.admin_user_actions.delete_many({"metadata.draft_id": draft})


def test_a_purge_still_works_when_the_drafts_league_is_already_gone(admin, security_db):
    draft = archived(security_db, "Orphan", days_ago=1, league_id="not-an-object-id")
    try:
        assert call("POST", admin, f"{draft}/purge").json()["status"] == "purged"
        assert security_db.admin_user_actions.find_one({"metadata.draft_id": draft, "action": "draft_purge"})["target_user_id"] is None
    finally:
        security_db.admin_user_actions.delete_many({"metadata.draft_id": draft})


def test_a_drafts_audit_history_lists_its_archive_restore_and_purge_actions_newest_first(admin, security_db):
    draft = str(ObjectId())
    base = datetime.now(timezone.utc)
    for action, offset in (("draft_archive", 3), ("draft_restore", 2), ("draft_purge", 1), ("something_else", 0)):
        security_db.admin_user_actions.insert_one({"action": action, "admin_id": "a1", "admin_email": "a@x.test", "admin_tier": "senior_admin", "reason": action, "metadata": {"draft_id": draft},
                                                   "ts": (base - timedelta(hours=offset)).isoformat()})
    try:
        body = call("GET", admin, f"{draft}/audit").json()
        assert [e["action"] for e in body["entries"]] == ["draft_purge", "draft_restore", "draft_archive"] and body["count"] == 3
        assert body["entries"][0]["admin_tier"] == "senior_admin" and body["entries"][0]["prior_state"] == {}
        assert call("GET", admin, f"{ObjectId()}/audit").json()["entries"] == []
    finally:
        security_db.admin_user_actions.delete_many({"metadata.draft_id": draft})


def test_ordinary_users_cannot_see_or_change_archived_drafts(security_users):
    user = security_users()
    draft = str(ObjectId())
    assert [call(m, user["headers"], p).status_code for m, p in (("GET", "archived"), ("GET", f"{draft}/audit"), ("POST", f"{draft}/purge"), ("POST", f"{draft}/restore"))] == [403] * 4
