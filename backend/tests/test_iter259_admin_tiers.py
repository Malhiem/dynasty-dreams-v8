"""Admin tools follow the permission tiers; tier changes are guarded."""
import os

import requests
from bson import ObjectId

from security_http_fixtures import security_db, security_users  # noqa: F401

BASE = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"
ADMIN_PW = os.environ["ADMIN_PASSWORD"]


def login(email, password):
    s = requests.Session()
    assert s.post(f"{BASE}/auth/login", json={"email": email, "password": password}).ok
    return s


def test_history_tools_follow_the_permission_tier(security_db, security_users):
    commissioner, plain = security_users(), security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t259", "commissioner_id": commissioner["id"], "season": "2026-27",
                                    "scoring_format": "h2h-categories", "current_teams": 0, "max_teams": 4})
    try:
        requests.put(f"{BASE}/leagues/{lid}", json={"scoring_format": "h2h-each"}, headers=commissioner["headers"])
        entry = str(security_db.league_settings_history.find_one({"league_id": str(lid)})["_id"])
        hist, restore = f"{BASE}/admin/leagues/{lid}/settings-history", f"{BASE}/admin/leagues/{lid}/settings-history/{entry}/restore"
        # tiers, set directly: a moderator gets nothing, an admin can read, only a senior admin can restore
        for tier, can_read, can_restore in (("user", False, False), ("moderator", False, False), ("admin", True, False)):
            security_db.users.update_one({"_id": ObjectId(plain["id"])}, {"$set": {"permission_tier": tier, "role": "user" if tier == "user" else "admin"}})
            assert requests.get(hist, headers=plain["headers"]).ok is can_read, tier
            assert requests.post(restore, headers=plain["headers"]).status_code == 403, tier
        assert requests.get(f"{BASE}/admin/leagues/search", params={"q": "t259"}, headers=plain["headers"]).ok       # still an admin
        security_db.users.update_one({"_id": ObjectId(plain["id"])}, {"$set": {"permission_tier": "senior_admin"}})
        assert requests.post(restore, headers=plain["headers"]).status_code == 200
        assert security_db.leagues.find_one({"_id": lid})["scoring_format"] == "h2h-categories"
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.league_settings_history.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})


def test_permission_tier_changes_are_guarded(security_db, security_users):
    target = security_users()
    admin = login(os.environ["ADMIN_EMAIL"], ADMIN_PW)
    url = lambda uid: f"{BASE}/admin/platform/users/{uid}/permission-tier"
    try:
        # granting admin access needs the granter's password again
        body = {"tier": "admin", "reason": "test"}
        assert admin.post(url(target["id"]), json=body).status_code == 403
        assert admin.post(url(target["id"]), json={**body, "password": "wrong"}).status_code == 403
        assert admin.post(url(target["id"]), json={**body, "password": ADMIN_PW}).status_code == 200
        assert security_db.users.find_one({"_id": ObjectId(target["id"])})["permission_tier"] == "admin"
        # lowering access does not need it
        assert admin.post(url(target["id"]), json={"tier": "moderator", "reason": "test"}).status_code == 200
        # nobody changes their own tier
        me = admin.get(f"{BASE}/auth/me").json()
        assert admin.post(url(me["id"]), json={"tier": "user", "reason": "x"}).status_code == 403
    finally:
        security_db.users.update_one({"_id": ObjectId(target["id"])}, {"$unset": {"permission_tier": ""}, "$set": {"role": "user"}})
