"""Staff actions on one user: what each one changes, what it records, and who may run it."""
import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

BASE = f"{API_URL}/api/admin/platform/users"


def _post(user_id, action, body=None, headers=None):
    return requests.post(f"{BASE}/{user_id}/{action}", json=body if body is not None else {}, headers=headers, timeout=20)


def _audit_rows(db, user_id, action):
    return list(db.admin_user_actions.find({"target_user_id": user_id, "action": action}))


def _cleanup(db, *user_ids):
    ids = list(user_ids)
    db.admin_user_actions.delete_many({"target_user_id": {"$in": ids}})
    db.notifications.delete_many({"user_id": {"$in": ids}})
    db.password_reset_audit.delete_many({"user_id": {"$in": ids}})
    db.user_support_links.delete_many({"user_id": {"$in": ids}})
    db.user_sessions.delete_many({"user_id": {"$in": ids}})


def test_deleting_a_user_anonymises_them_but_keeps_the_record_and_needs_confirmation(security_users, security_db):
    target = security_users()
    admin = admin_headers()
    try:
        assert _post(target["id"], "delete", {}, admin).status_code == 400
        assert security_db.users.find_one({"_id": ObjectId(target["id"])})["email"] == target["email"]
        response = _post(target["id"], "delete", {"confirm": True, "reason": "gdpr request"}, admin)
        assert response.status_code == 200, response.text
        marker = response.json()["anon_marker"]
        row = security_db.users.find_one({"_id": ObjectId(target["id"])})
        assert row["status"] == "deleted" and row["is_active"] is False
        assert row["email"] == f"{marker}@anonymised.local" and row["username"] == marker and row["phone"] is None
        assert "password_hash" not in row
        audit = _audit_rows(security_db, target["id"], "delete_hard")
        assert len(audit) == 1 and audit[0]["prior_state"]["email"] == target["email"] and audit[0]["reason"] == "gdpr request"
        # the old credentials no longer work
        login = requests.post(f"{API_URL}/api/auth/login", json={"email": target["email"], "password": "x"}, timeout=20)
        assert login.status_code in (400, 401, 403)
    finally:
        _cleanup(security_db, target["id"])


def test_unknown_and_malformed_user_ids_are_rejected(security_users):
    admin = admin_headers()
    assert _post("not-an-id", "verify-phone", {}, admin).status_code == 400
    assert _post(str(ObjectId()), "verify-phone", {}, admin).status_code == 404
    assert _post(str(ObjectId()), "reset-password", {}, admin).status_code == 404


def test_reset_password_issues_a_token_records_it_and_tells_the_user(security_users, security_db):
    target = security_users()
    try:
        response = _post(target["id"], "reset-password", {}, admin_headers())
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] and body["mocked"] and body["expires_at"]
        assert "token" not in body and "password" not in body  # staff never see the secret
        issued = security_db.password_reset_audit.find_one({"user_id": target["id"]})
        assert issued["outcome"] == "issued" and issued["issued_by_admin"]
        assert _audit_rows(security_db, target["id"], "reset_password")
        assert security_db.notifications.find_one({"user_id": target["id"], "type": "admin_action.reset_password"})
    finally:
        _cleanup(security_db, target["id"])


def test_verify_phone_marks_the_phone_verified_and_remembers_the_old_state(security_users, security_db):
    target = security_users()
    try:
        assert _post(target["id"], "verify-phone", {}, admin_headers()).status_code == 200
        assert security_db.users.find_one({"_id": ObjectId(target["id"])})["phone_verified"] is True
        assert _audit_rows(security_db, target["id"], "verify_phone")[0]["prior_state"] == {"phone_verified": False}
    finally:
        _cleanup(security_db, target["id"])


def test_unlink_sso_removes_only_the_named_provider(security_users, security_db):
    target = security_users()
    security_db.users.update_one({"_id": ObjectId(target["id"])}, {"$set": {"linked_sso_accounts": [
        {"provider": "google", "sub": "g1"}, {"provider": "apple", "sub": "a1"}, "github"]}})
    try:
        assert _post(target["id"], "unlink-sso", {}, admin_headers()).status_code == 400
        assert _post(target["id"], "unlink-sso", {"provider": "google"}, admin_headers()).status_code == 200
        assert _post(target["id"], "unlink-sso", {"provider": "github"}, admin_headers()).status_code == 200
        assert security_db.users.find_one({"_id": ObjectId(target["id"])})["linked_sso_accounts"] == [{"provider": "apple", "sub": "a1"}]
        assert len(_audit_rows(security_db, target["id"], "unlink_sso")) == 2
    finally:
        _cleanup(security_db, target["id"])


def test_revoke_session_only_touches_that_users_session(security_users, security_db):
    target, other = security_users(), security_users()
    mine = security_db.user_sessions.insert_one({"user_id": target["id"], "revoked": False}).inserted_id
    theirs = security_db.user_sessions.insert_one({"user_id": other["id"], "revoked": False}).inserted_id
    admin = admin_headers()
    try:
        assert _post(target["id"], "revoke-session", {}, admin).status_code == 400
        assert _post(target["id"], "revoke-session", {"session_id": "nope"}, admin).status_code == 400
        assert _post(target["id"], "revoke-session", {"session_id": str(theirs)}, admin).status_code == 404  # not this user's
        assert _post(target["id"], "revoke-session", {"session_id": str(mine)}, admin).status_code == 200
        assert security_db.user_sessions.find_one({"_id": mine})["revoked"] is True
        assert security_db.user_sessions.find_one({"_id": theirs})["revoked"] is False
    finally:
        _cleanup(security_db, target["id"], other["id"])


def test_removing_a_user_from_a_league_frees_their_team_and_can_pause_the_league(private_team, security_db):
    owner, league_id = private_team["owner"], private_team["league_id"]
    admin = admin_headers()
    try:
        assert _post(owner["id"], "remove-from-league", {}, admin).status_code == 400
        assert _post(owner["id"], "remove-from-league", {"league_id": league_id, "handover_mode": "bogus"}, admin).status_code == 400
        assert _post(owner["id"], "remove-from-league", {"league_id": str(ObjectId())}, admin).status_code == 404
        response = _post(owner["id"], "remove-from-league", {"league_id": league_id, "handover_mode": "pause", "reason": "inactive"}, admin)
        assert response.status_code == 200, response.text
        team_id = response.json()["team_id"]  # the owner's team in that league
        team = security_db.teams.find_one({"_id": ObjectId(team_id)})
        assert team["owner_id"] is None and team["owner_handover_mode"] == "pause" and team["owner_removed_at"]
        assert security_db.leagues.find_one({"_id": ObjectId(league_id)})["status"] == "paused"
        assert _audit_rows(security_db, owner["id"], "remove_from_league")[0]["prior_state"]["owner_id"] == owner["id"]
        # removing again takes the owner's next team until none is left
        security_db.teams.update_many({"league_id": league_id}, {"$set": {"owner_id": None}})
        assert _post(owner["id"], "remove-from-league", {"league_id": league_id}, admin).status_code == 404
    finally:
        _cleanup(security_db, owner["id"])


def test_a_default_handover_leaves_the_league_running(private_team, security_db):
    owner, league_id = private_team["owner"], private_team["league_id"]
    before = security_db.leagues.find_one({"_id": ObjectId(league_id)}).get("status")
    try:
        response = _post(owner["id"], "remove-from-league", {"league_id": league_id}, admin_headers())
        assert response.status_code == 200
        assert security_db.leagues.find_one({"_id": ObjectId(league_id)}).get("status") == before
        assert security_db.teams.find_one({"_id": ObjectId(response.json()["team_id"])})["owner_handover_mode"] == "commissioner"
    finally:
        _cleanup(security_db, owner["id"])


def test_transfer_commissioner_changes_the_commissioner_and_keeps_the_old_one_in_the_audit(private_team, security_users, security_db):
    owner, league_id = private_team["owner"], private_team["league_id"]
    new_commish = security_users()
    admin = admin_headers()
    try:
        assert _post(owner["id"], "transfer-commissioner", {"league_id": league_id}, admin).status_code == 400
        assert _post(owner["id"], "transfer-commissioner", {"league_id": str(ObjectId()), "new_commissioner_user_id": new_commish["id"]}, admin).status_code == 404
        assert _post(owner["id"], "transfer-commissioner", {"league_id": "bad", "new_commissioner_user_id": new_commish["id"]}, admin).status_code == 404
        response = _post(owner["id"], "transfer-commissioner", {"league_id": league_id, "new_commissioner_user_id": new_commish["id"], "reason": "handover"}, admin)
        assert response.status_code == 200, response.text
        assert security_db.leagues.find_one({"_id": ObjectId(league_id)})["commissioner_id"] == new_commish["id"]
        assert _audit_rows(security_db, owner["id"], "transfer_commissioner")[0]["prior_state"] == {"commissioner_id": owner["id"]}
    finally:
        _cleanup(security_db, owner["id"], new_commish["id"])


def test_money_and_content_actions_are_recorded_as_mocked_audit_rows(security_users, security_db):
    target = security_users()
    admin = admin_headers()
    try:
        assert _post(target["id"], "void-payout", {"payout_id": "p1", "reason": "dup"}, admin).json()["mocked"] is True
        assert _post(target["id"], "manual-payout", {"amount_cents": 500, "currency": "USD", "reason": "goodwill"}, admin).json()["mocked"] is True
        assert _post(target["id"], "resend-verification", {}, admin).json()["mocked"] is True
        assert _post(target["id"], "delete-content", {"content_type": "nonsense"}, admin).status_code == 400
        assert _post(target["id"], "delete-content", {"content_type": "forum_post", "content_id": "x1", "reason": "spam"}, admin).json()["mocked"]
        for action, key in [("void_payout", "payout_id"), ("manual_payout", "amount_cents"), ("delete_content", "content_type")]:
            rows = _audit_rows(security_db, target["id"], action)
            assert len(rows) == 1 and rows[0]["mocked"] is True and rows[0]["metadata"][key]
        assert _audit_rows(security_db, target["id"], "resend_verification")[0]["metadata"]["email"] == target["email"]
    finally:
        _cleanup(security_db, target["id"])


def test_linking_a_support_ticket_stores_the_link_and_needs_a_ticket_id(security_users, security_db):
    target = security_users()
    admin = admin_headers()
    try:
        assert _post(target["id"], "link-support-ticket", {"ticket_url": "http://x"}, admin).status_code == 400
        assert _post(target["id"], "link-support-ticket", {"ticket_id": " T-9 ", "ticket_url": "https://help.example/T-9", "note": "billing"}, admin).status_code == 200
        link = security_db.user_support_links.find_one({"user_id": target["id"]})
        assert link["ticket_id"] == "T-9" and link["note"] == "billing" and link["linked_by"]
    finally:
        _cleanup(security_db, target["id"])


def test_only_the_right_kind_of_staff_may_run_each_action(security_users, security_db):
    target, plain, moderator, plain_admin = security_users(), security_users(), security_users(), security_users()
    security_db.users.update_one({"_id": ObjectId(moderator["id"])}, {"$set": {"permission_tier": "moderator"}})
    security_db.users.update_one({"_id": ObjectId(plain_admin["id"])}, {"$set": {"permission_tier": "admin"}})
    try:
        for action in ("verify-phone", "reset-password", "delete-content", "manual-payout", "delete"):
            assert _post(target["id"], action, {"confirm": True, "content_type": "avatar"}).status_code == 401
            assert _post(target["id"], action, {"confirm": True, "content_type": "avatar"}, plain["headers"]).status_code == 403
        # a moderator may only run the soft actions
        assert _post(target["id"], "delete-content", {"content_type": "avatar"}, moderator["headers"]).status_code == 200
        assert _post(target["id"], "verify-phone", {}, moderator["headers"]).status_code == 403
        assert _post(target["id"], "reset-password", {}, moderator["headers"]).status_code == 403
        # an admin may run ordinary actions but not the irreversible ones
        assert _post(target["id"], "verify-phone", {}, plain_admin["headers"]).status_code == 200
        for action in ("delete", "manual-payout", "void-payout"):
            blocked = _post(target["id"], action, {"confirm": True}, plain_admin["headers"])
            assert blocked.status_code == 403 and "senior_admin" in blocked.text
        assert security_db.users.find_one({"_id": ObjectId(target["id"])}).get("status") != "deleted"
    finally:
        _cleanup(security_db, target["id"])
