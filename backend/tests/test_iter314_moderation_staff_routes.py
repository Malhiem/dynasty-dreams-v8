"""Moderation staff routes: review queue, banned-word list, appeals queue and the chargeback flag."""
import uuid
from datetime import datetime, timezone

import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

BASE = f"{API_URL}/api/admin/platform"


def _tag():
    return f"t{uuid.uuid4().hex[:10]}"


def test_moderation_queue_filters_by_status_and_source_and_is_staff_only(security_db, security_users):
    tag = _tag()
    now = datetime.now(timezone.utc).isoformat()
    security_db.moderation_queue.insert_many([
        {"source": f"chat-{tag}", "content": "a", "status": "pending", "severity": "high", "matched_word": "x", "created_at": now},
        {"source": f"chat-{tag}", "content": "b", "status": "approved", "created_at": now, "resolved_at": now, "resolved_by_email": "a@b.c"},
        {"source": f"team_name-{tag}", "content": "c", "status": "deleted", "created_at": now, "auto_flagged": False},
    ])
    admin = admin_headers()
    try:
        pending = requests.get(f"{BASE}/moderation-queue", params={"source": f"chat-{tag}"}, headers=admin, timeout=20).json()
        assert [i["content"] for i in pending["items"]] == ["a"] and pending["items"][0]["severity"] == "high"
        assert pending["pending_count"] >= 1
        everything = requests.get(f"{BASE}/moderation-queue", params={"status": "all", "source": f"chat-{tag}"}, headers=admin, timeout=20).json()
        assert {i["content"] for i in everything["items"]} == {"a", "b"}
        deleted = requests.get(f"{BASE}/moderation-queue", params={"status": "deleted", "source": f"team_name-{tag}"}, headers=admin, timeout=20).json()
        assert deleted["items"][0]["auto_flagged"] is False
        assert requests.get(f"{BASE}/moderation-queue", params={"status": "bogus"}, headers=admin, timeout=20).status_code == 422
        assert requests.get(f"{BASE}/moderation-queue", timeout=20).status_code == 401
        assert requests.get(f"{BASE}/moderation-queue", headers=security_users()["headers"], timeout=20).status_code == 403
    finally:
        security_db.moderation_queue.delete_many({"source": {"$regex": tag}})


def test_keyword_filters_can_be_added_once_listed_and_removed(security_db, security_users):
    word = f"zzword{uuid.uuid4().hex[:8]}"
    admin = admin_headers()
    try:
        assert requests.post(f"{BASE}/keyword-filters", json={"word": "  "}, headers=admin, timeout=20).status_code == 400
        assert requests.post(f"{BASE}/keyword-filters", json={"word": word, "severity": "extreme"}, headers=admin, timeout=20).status_code == 400
        created = requests.post(f"{BASE}/keyword-filters", json={"word": word.upper(), "severity": "high"}, headers=admin, timeout=20).json()
        assert created["ok"] and created["deduped"] is False
        again = requests.post(f"{BASE}/keyword-filters", json={"word": word}, headers=admin, timeout=20).json()
        assert again["deduped"] is True and again["filter_id"] == created["filter_id"]
        listed = requests.get(f"{BASE}/keyword-filters", headers=admin, timeout=20).json()["filters"]
        mine = [f for f in listed if f["word"] == word]
        assert len(mine) == 1 and mine[0]["severity"] == "high" and mine[0]["created_by_email"]
        assert requests.delete(f"{BASE}/keyword-filters/{created['filter_id']}", headers=admin, timeout=20).json() == {"ok": True}
        assert requests.delete(f"{BASE}/keyword-filters/{created['filter_id']}", headers=admin, timeout=20).status_code == 404
        assert requests.delete(f"{BASE}/keyword-filters/not-an-id", headers=admin, timeout=20).status_code == 400
        assert not [f for f in requests.get(f"{BASE}/keyword-filters", headers=admin, timeout=20).json()["filters"] if f["word"] == word]
        user = security_users()["headers"]
        for call in (lambda h: requests.get(f"{BASE}/keyword-filters", headers=h, timeout=20),
                     lambda h: requests.post(f"{BASE}/keyword-filters", json={"word": word}, headers=h, timeout=20),
                     lambda h: requests.delete(f"{BASE}/keyword-filters/{ObjectId()}", headers=h, timeout=20)):
            assert call({}).status_code == 401 and call(user).status_code == 403
        assert security_db.keyword_filters.count_documents({"word": word}) == 0
    finally:
        security_db.keyword_filters.delete_many({"word": word})


def test_chargeback_flags_stack_on_the_user_and_mark_payment_fraud(security_users, security_db):
    target = security_users()
    admin = admin_headers()
    url = f"{BASE}/users/{target['id']}/flag-chargeback"
    first = requests.post(url, json={"amount_cents": 1500, "reason": " stolen card " + "x" * 600, "stripe_charge_id": "ch_1"}, headers=admin, timeout=20)
    assert first.status_code == 200 and first.json() == {"ok": True, "user_id": target["id"]}
    assert requests.post(url, json={}, headers=admin, timeout=20).status_code == 200
    row = security_db.users.find_one({"_id": ObjectId(target["id"])})
    assert row["payment_fraud_flag"] is True and len(row["chargeback_flags"]) == 2
    assert row["chargeback_flags"][0]["amount_cents"] == 1500 and len(row["chargeback_flags"][0]["reason"]) == 500
    assert row["chargeback_flags"][0]["flagged_by_email"]
    assert requests.post(f"{BASE}/users/bad/flag-chargeback", json={}, headers=admin, timeout=20).status_code == 400
    assert requests.post(f"{BASE}/users/{ObjectId()}/flag-chargeback", json={}, headers=admin, timeout=20).status_code == 404
    assert requests.post(url, json={}, timeout=20).status_code == 401
    assert requests.post(url, json={}, headers=security_users()["headers"], timeout=20).status_code == 403
    assert len(security_db.users.find_one({"_id": ObjectId(target["id"])})["chargeback_flags"]) == 2


def test_the_appeals_queue_is_filterable_and_resolving_an_appeal_restores_the_account(security_users, security_db):
    banned, other = security_users(), security_users()
    security_db.users.update_one({"_id": ObjectId(banned["id"])}, {"$set": {"status": "banned", "ban_reason": "spam"}})
    now = datetime.now(timezone.utc).isoformat()
    mine = security_db.user_appeals.insert_one({"user_id": banned["id"], "user_email": banned["email"], "message": "sorry", "status": "open",
                                                "ban_reason": "spam", "created_at": now}).inserted_id
    denied = security_db.user_appeals.insert_one({"user_id": other["id"], "user_email": other["email"], "message": "no", "status": "denied", "created_at": now}).inserted_id
    admin = admin_headers()
    try:
        opened = requests.get(f"{BASE}/appeals", headers=admin, timeout=20).json()["appeals"]
        assert str(mine) in {a["appeal_id"] for a in opened} and str(denied) not in {a["appeal_id"] for a in opened}
        everything = requests.get(f"{BASE}/appeals", params={"status": "all"}, headers=admin, timeout=20).json()["appeals"]
        assert {str(mine), str(denied)} <= {a["appeal_id"] for a in everything}
        assert requests.get(f"{BASE}/appeals", params={"status": "weird"}, headers=admin, timeout=20).status_code == 422
        assert requests.get(f"{BASE}/appeals", timeout=20).status_code == 401
        assert requests.get(f"{BASE}/appeals", headers=banned["headers"], timeout=20).status_code == 403
        resolve = lambda aid, body: requests.post(f"{BASE}/appeals/{aid}/resolve", json=body, headers=admin, timeout=20)  # noqa: E731
        assert resolve(mine, {"action": "maybe"}).status_code == 400
        assert resolve("bad", {"action": "approved"}).status_code == 400
        assert resolve(denied, {"action": "approved"}).status_code == 404  # already resolved
        assert security_db.users.find_one({"_id": ObjectId(banned["id"])})["status"] == "banned"
        done = resolve(mine, {"action": "approved", "note": "first offence"})
        assert done.status_code == 200, done.text
        user = security_db.users.find_one({"_id": ObjectId(banned["id"])})
        assert user["status"] == "active" and "ban_reason" not in user
        saved = security_db.user_appeals.find_one({"_id": mine})
        assert saved["status"] == "approved" and saved["resolution_note"] == "first offence" and saved["resolved_by_email"]
        assert resolve(mine, {"action": "denied"}).status_code == 404
    finally:
        security_db.user_appeals.delete_many({"_id": {"$in": [mine, denied]}})
