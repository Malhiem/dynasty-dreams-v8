"""League data is readable only by league members: no anonymous reads, and a signed-in outsider is refused."""
import os

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import security_db, security_users  # noqa: F401

BASE = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"


@pytest.fixture
def world(security_db, security_users):
    member, outsider = security_users(), security_users()
    lid, tid, trade = ObjectId(), ObjectId(), ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t258", "commissioner_id": member["id"], "season": "2026-27",
                                    "scoring_format": "h2h-points", "current_teams": 1, "max_teams": 4})
    security_db.teams.insert_one({"_id": tid, "league_id": str(lid), "name": "Mine", "owner_id": member["id"], "co_owner_ids": [],
                                  "roster": [], "wins": 0, "losses": 0, "points_for": 0})
    security_db.trades.insert_one({"_id": trade, "league_id": str(lid), "status": "proposed", "proposer_id": member["id"],
                                   "proposer_team_id": str(tid), "receiver_team_id": str(tid), "proposer_assets": [], "receiver_assets": []})
    item = security_db.trade_block.insert_one({"league_id": str(lid), "team_id": str(tid), "owner_id": member["id"], "owner_name": "m",
                                               "item_type": "player", "note": "private note", "created_at": __import__("datetime").datetime.now()}).inserted_id
    yield {"member": member, "outsider": outsider, "lid": str(lid), "tid": str(tid), "trade": str(trade)}
    security_db.leagues.delete_one({"_id": lid})
    security_db.teams.delete_many({"league_id": str(lid)})
    security_db.trades.delete_one({"_id": trade})
    security_db.trade_block.delete_one({"_id": item})


def reads(w):
    lid, trade = w["lid"], w["trade"]
    return [("GET", f"/trades/{trade}/thread", None), ("POST", f"/trades/{trade}/evaluate-conditions", None),
            ("GET", f"/trades/{trade}/votes", None),
            ("GET", "/waivers/order", {"league_id": lid}), ("GET", "/waivers/history", {"league_id": lid}),
            ("GET", "/waivers/next-run", {"league_id": lid}), ("GET", "/waivers/claims", {"league_id": lid}),
            ("GET", "/waivers/available", {"league_id": lid}), ("GET", "/waivers/suggest", {"league_id": lid}),
            ("GET", "/trade-block", {"league_id": lid}),
            ("GET", f"/players/{ObjectId()}/ownership-history", {"league_id": lid}),
            ("GET", f"/players/{ObjectId()}/lineup-history", {"league_id": lid, "team_id": w["tid"]})]


def test_anonymous_callers_cannot_read_league_data(world):
    for method, path, params in reads(world):
        r = requests.request(method, BASE + path, params=params, timeout=15)
        assert r.status_code == 401, (method, path, r.status_code)


def test_a_signed_in_outsider_is_refused(world):
    for method, path, params in reads(world):
        r = requests.request(method, BASE + path, params=params, headers=world["outsider"]["headers"], timeout=15)
        assert r.status_code == 403, (method, path, r.status_code, r.text[:80])


def test_members_still_read_their_own_league(world):
    for method, path, params in reads(world):
        r = requests.request(method, BASE + path, params=params, headers=world["member"]["headers"], timeout=15)
        assert r.status_code not in (401, 403), (method, path, r.status_code, r.text[:80])
    ok = requests.get(BASE + "/waivers/order", params={"league_id": world["lid"]}, headers=world["member"]["headers"])
    assert ok.status_code == 200 and ok.json()[0]["team_name"] == "Mine"


def test_the_trade_block_without_a_league_only_lists_the_callers_leagues(world):
    mine = requests.get(BASE + "/trade-block", headers=world["member"]["headers"]).json()
    assert any(i.get("note") == "private note" for i in mine)
    theirs = requests.get(BASE + "/trade-block", headers=world["outsider"]["headers"]).json()
    assert not any(i.get("note") == "private note" for i in theirs)
    # waiver claims and history without a league are scoped the same way
    for path in ("/waivers/claims", "/waivers/history"):
        assert requests.get(BASE + path, headers=world["outsider"]["headers"]).json() == []


def test_the_admin_account_is_never_seeded_with_a_built_in_password():
    from server import admin_seed_password
    assert admin_seed_password({}) is None
    assert admin_seed_password({"ADMIN_PASSWORD": ""}) is None
    assert admin_seed_password({"ADMIN_PASSWORD": "admin123"}) is None           # the old default
    assert admin_seed_password({"ADMIN_PASSWORD": "a-long-unique-secret"}) == "a-long-unique-secret"


def test_the_environment_admin_is_only_a_one_time_bootstrap():
    from services.admin_access import bootstrap_admin_action as act
    assert act(account_exists=False, senior_admin_exists=False, e2e_mode=False) == "create"
    assert act(account_exists=False, senior_admin_exists=True, e2e_mode=False) == "skip"    # already bootstrapped
    assert act(account_exists=True, senior_admin_exists=True, e2e_mode=False) == "skip"     # never overwrite the password
    assert act(account_exists=True, senior_admin_exists=False, e2e_mode=False) == "skip"
    assert act(account_exists=True, senior_admin_exists=True, e2e_mode=True) == "reset"     # the throwaway E2E stack only


def test_tiers_fall_back_on_the_legacy_role_like_the_admin_actions_do():
    from services.admin_access import admin_tier, has_tier
    assert admin_tier({"role": "admin"}) == "senior_admin"
    assert admin_tier({"role": "admin", "permission_tier": "admin"}) == "admin"
    assert admin_tier({"role": "user"}) == "user" and admin_tier(None) == "user"
    assert has_tier({"permission_tier": "admin", "role": "admin"}, "admin")
    assert not has_tier({"permission_tier": "admin", "role": "admin"}, "senior_admin")
    assert not has_tier({"permission_tier": "moderator", "role": "admin"}, "admin")
