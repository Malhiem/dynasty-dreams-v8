"""Signing in: lockout after repeated failures, banned and suspended accounts, and the audit trail."""
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, PASSWORD, security_db, security_users  # noqa: F401


def _login(user, password=PASSWORD, **extra):
    return requests.post(f"{API_URL}/api/auth/login", json={"email": user["email"], "password": password, **extra}, timeout=15)


def _set(db, user, **fields):
    db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": fields})


def _clean(db, user):
    db.login_attempts.delete_many({"identifier": {"$regex": f":{user['email']}$"}})
    db.user_login_audit.delete_many({"user_id": user["id"]})


def test_a_correct_password_signs_in_sets_cookies_and_leaves_an_audit_row(security_users, security_db):
    user = security_users()
    try:
        response = _login(user, device_hash="device-abc")
        assert response.status_code == 200 and response.json()["email"] == user["email"] and response.json()["access_token"]
        assert {"access_token", "refresh_token"} <= set(response.cookies.keys())
        audit = security_db.user_login_audit.find_one({"user_id": user["id"]})
        assert audit["device_hash"] == "device-abc" and audit["email"] == user["email"]
    finally:
        _clean(security_db, user)


def test_a_malformed_sign_in_is_a_validation_error(security_users):
    assert requests.post(f"{API_URL}/api/auth/login", json={"email": "not-an-email"}, timeout=10).status_code == 422


def test_five_wrong_passwords_lock_the_account_for_a_while_and_a_success_clears_the_count(security_users, security_db):
    user = security_users()
    try:
        for _ in range(4):
            assert _login(user, "wrong").status_code == 401
        assert _login(user).status_code == 200, "a correct password before the limit resets the count"
        for _ in range(5):
            assert _login(user, "wrong").status_code == 401
        locked = _login(user)
        assert locked.status_code == 429, "even the right password is refused while locked"
        security_db.login_attempts.update_many({"identifier": {"$regex": f":{user['email']}$"}},
                                               {"$set": {"lockout_until": datetime.now(timezone.utc) - timedelta(minutes=1)}})
        assert _login(user).status_code == 200, "the lock ends when its time is up"
    finally:
        _clean(security_db, user)


def test_an_unknown_email_gets_the_same_answer_as_a_wrong_password():
    response = requests.post(f"{API_URL}/api/auth/login", json={"email": "nobody-here@example.com", "password": "x"}, timeout=10)
    assert response.status_code == 401 and response.json()["detail"] == "Invalid email or password"


def test_banned_accounts_cannot_sign_in(security_users, security_db):
    user = security_users()
    try:
        _set(security_db, user, status="banned")
        refused = _login(user)
        assert refused.status_code == 403 and "banned" in refused.json()["detail"]
    finally:
        _clean(security_db, user)


def test_suspended_accounts_are_refused_until_the_suspension_ends_and_then_reactivated(security_users, security_db):
    user = security_users()
    try:
        until = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        _set(security_db, user, status="suspended", ban_expires_at=until)
        refused = _login(user)
        assert refused.status_code == 403 and f"suspended until {until}" in refused.json()["detail"]

        _set(security_db, user, ban_expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), ban_reason="spam", ban_reason_code="S1")
        assert _login(user).status_code == 200
        stored = security_db.users.find_one({"_id": ObjectId(user["id"])})
        assert stored["status"] == "active" and "ban_expires_at" not in stored and "ban_reason" not in stored

        _set(security_db, user, status="suspended", ban_expires_at="garbage")
        assert _login(user).status_code == 403, "an unreadable end date keeps the account suspended"
        security_db.users.update_one({"_id": ObjectId(user["id"])}, {"$unset": {"ban_expires_at": ""}})
        assert _login(user).status_code == 403, "a suspension with no end date is still a suspension"
    finally:
        _clean(security_db, user)
