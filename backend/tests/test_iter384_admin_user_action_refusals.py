"""Platform-admin user actions refuse incomplete or unsafe requests before changing anything, and never act without the right admin tier."""
import os

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def act(headers, user_id, action, **body):
    return requests.post(f"{API_URL}/api/admin/platform/users/{user_id}/{action}", headers=headers, json=body, timeout=20)


@pytest.mark.parametrize("action,body,message", [
    ("suspend", {"duration_days": 0}, "duration_days must be >= 1"),
    ("suspend", {}, "duration_days must be >= 1"),
    ("edit-username", {"username": "  "}, "username is required"),
    ("mute", {"duration_hours": -2}, "duration_hours must be >= 1"),
    ("adjust-tier", {"tier": " "}, "tier is required"),
    ("promo-credit", {"amount_cents": 0}, "amount_cents must be non-zero"),
    ("gdpr-delete", {"reason": "please"}, "confirm=true required"),
])
def test_incomplete_requests_are_refused_with_a_reason_and_leave_the_account_untouched(admin, security_users, security_db, action, body, message):
    target = security_users()
    before = security_db.users.find_one({"_id": ObjectId(target["id"])})
    refused = act(admin, target["id"], action, **body)
    assert refused.status_code == 400 and refused.json()["detail"] == message
    after = security_db.users.find_one({"_id": ObjectId(target["id"])})
    assert {k: after.get(k) for k in ("status", "username", "email", "tier")} == {k: before.get(k) for k in ("status", "username", "email", "tier")}
    assert security_db.admin_user_actions.count_documents({"target_user_id": target["id"], "action": action.replace("-", "_")}) == 0


def test_resetting_a_team_needs_both_ids_a_real_team_and_one_of_its_own_snapshots(admin, security_users, security_db):
    target = security_users()
    team = str(security_db.teams.insert_one({"league_id": "L", "name": "Reset Me", "owner_id": target["id"], "roster": ["a"]}).inserted_id)
    other_team = str(security_db.teams.insert_one({"league_id": "L", "name": "Not Mine", "owner_id": "x", "roster": []}).inserted_id)
    foreign_snapshot = str(security_db.roster_snapshots.insert_one({"team_id": other_team, "roster": ["z"]}).inserted_id)
    own_snapshot = str(security_db.roster_snapshots.insert_one({"team_id": team, "roster": ["old-1", "old-2"], "lineup": {"old-1": {"section": "bench"}}, "faab_remaining": 40}).inserted_id)
    try:
        assert act(admin, target["id"], "reset-team", team_id=team).json()["detail"] == "team_id and snapshot_id are required"
        assert act(admin, target["id"], "reset-team", snapshot_id=own_snapshot).status_code == 400
        assert act(admin, target["id"], "reset-team", team_id=str(ObjectId()), snapshot_id=own_snapshot).json()["detail"] == "Team not found"
        assert act(admin, target["id"], "reset-team", team_id="garbage", snapshot_id="garbage").json()["detail"] == "Team not found"
        assert act(admin, target["id"], "reset-team", team_id=team, snapshot_id=foreign_snapshot).json()["detail"] == "Snapshot not found for this team", "another team's snapshot cannot be applied"
        assert security_db.teams.find_one({"_id": ObjectId(team)})["roster"] == ["a"]
        done = act(admin, target["id"], "reset-team", team_id=team, snapshot_id=own_snapshot, reason="  commissioner mistake ").json()
        assert done["ok"] and done["restored_from_snapshot"] == own_snapshot
        restored = security_db.teams.find_one({"_id": ObjectId(team)})
        assert restored["roster"] == ["old-1", "old-2"] and restored["faab_remaining"] == 40 and restored["last_restored_from"] == own_snapshot
        undo = security_db.roster_snapshots.find_one({"_id": ObjectId(done["pre_restore_snapshot_id"])})
        assert undo["roster"] == ["a"] and undo["reason"] == f"pre_admin_reset_of_{own_snapshot}", "the restore can itself be undone"
    finally:
        security_db.teams.delete_many({"_id": {"$in": [ObjectId(team), ObjectId(other_team)]}})
        security_db.roster_snapshots.delete_many({"team_id": {"$in": [team, other_team]}})
        security_db.admin_user_actions.delete_many({"target_user_id": target["id"]})


def test_only_a_senior_admin_can_change_permission_tiers_and_other_tiers_cannot_even_reach_user_actions(security_users, security_db):
    moderator, target = security_users(), security_users()
    security_db.users.update_one({"_id": ObjectId(moderator["id"])}, {"$set": {"role": "admin", "permission_tier": "admin"}})
    try:
        refused = act(moderator["headers"], target["id"], "permission-tier", tier="moderator")
        assert refused.status_code == 403 and "Only senior_admin" in refused.json()["detail"]
        assert security_db.users.find_one({"_id": ObjectId(target["id"])}).get("permission_tier") in (None, "user")
        plain = security_users()
        assert act(plain["headers"], target["id"], "permission-tier", tier="admin").status_code == 403
        assert act(plain["headers"], target["id"], "suspend", duration_days=3).status_code == 403
        assert requests.post(f"{API_URL}/api/admin/platform/users/{target['id']}/suspend", json={"duration_days": 3}, timeout=10).status_code in (401, 403)
    finally:
        security_db.users.update_one({"_id": ObjectId(moderator["id"])}, {"$unset": {"permission_tier": ""}, "$set": {"role": "user"}})
