"""Commissioner cap settings: floor and ceiling consistency, what disabling the cap clears, the draft roster target rules, the premium trial clock and who may edit."""
import os
from datetime import datetime, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


def cap(headers, league, **body):
    return requests.put(f"{API_URL}/api/leagues/{league}/admin/cap-settings", headers=headers, json=body, timeout=20)


def reset(db, league):
    db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"premium": False, "salary_cap_enabled": False, "minors_enabled": False, "cap_floor_enabled": False},
                                                    "$unset": {"premium_trial_started_at": "", "salary_cap": "", "cap_floor": ""}})


def test_a_cap_needs_an_amount_and_a_floor_can_never_exceed_its_ceiling(private_team, security_db):
    league, headers = private_team["league_id"], private_team["owner"]["headers"]
    reset(security_db, league)
    assert "requires an amount" in cap(headers, league, salary_cap_enabled=True).json()["detail"]
    ok = cap(headers, league, salary_cap_enabled=True, salary_cap=88_000_000, salary_cap_year_plus_1=90_000_000, salary_cap_year_plus_1_tentative=True, cap_floor_enabled=True, cap_floor=60_000_000)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert (body["salary_cap"], body["cap_floor"], body["salary_cap_year_plus_1"], body["salary_cap_year_plus_1_tentative"]) == (88_000_000, 60_000_000, 90_000_000, True)
    assert "Salary floor cannot exceed its ceiling" in cap(headers, league, cap_floor=95_000_000).json()["detail"]
    assert "Salary floor cannot exceed its ceiling" in cap(headers, league, cap_floor_year_plus_1=99_000_000).json()["detail"]
    future = cap(headers, league, salary_cap_year_plus_2=95_000_000, salary_cap_year_plus_2_tentative=True, cap_floor_year_plus_2=70_000_000, cap_floor_year_plus_2_tentative=True, cap_floor_year_plus_1_tentative=True)
    assert future.status_code == 200 and future.json()["cap_floor_year_plus_2_tentative"] is True and future.json()["salary_cap_year_plus_2"] == 95_000_000


def test_turning_the_cap_off_clears_every_amount_and_the_floor_with_it(private_team, security_db):
    league, headers = private_team["league_id"], private_team["owner"]["headers"]
    reset(security_db, league)
    cap(headers, league, salary_cap_enabled=True, salary_cap=88_000_000, salary_cap_year_plus_1=90_000_000, salary_cap_year_plus_2=92_000_000, cap_floor_enabled=True, cap_floor=60_000_000, cap_floor_year_plus_1=61_000_000)
    off = cap(headers, league, salary_cap_enabled=False).json()
    assert off["salary_cap_enabled"] is False and off["cap_floor_enabled"] is False
    assert [off[k] for k in ("salary_cap", "salary_cap_year_plus_1", "salary_cap_year_plus_2", "cap_floor", "cap_floor_year_plus_1")] == [None] * 5
    no_cap_floor = cap(headers, league, cap_floor_enabled=True, cap_floor=50_000_000).json()
    assert no_cap_floor["cap_floor_enabled"] is False and no_cap_floor["cap_floor"] is None, "a floor cannot exist without a cap"
    only_floor_off = cap(headers, league, cap_floor_enabled=False).json()
    assert only_floor_off["cap_floor"] is None


def test_the_draft_roster_target_must_fit_the_roster_and_strict_mode_needs_a_target_covering_active_slots(private_team, security_db):
    league, headers = private_team["league_id"], private_team["owner"]["headers"]
    reset(security_db, league)
    assert "exceeds roster capacity" in cap(headers, league, draft_roster_target=150).json()["detail"]
    assert "cover all required active positions" in cap(headers, league, salary_adherence_mode="strict").json()["detail"], "strict mode with no target at all is refused too"
    assert "cover all required active positions" in cap(headers, league, salary_adherence_mode="strict", draft_roster_target=1).json()["detail"]
    loose = cap(headers, league, salary_adherence_mode="informal", draft_roster_target=5, ir_salary_charge_pct=50, default_rookie_aav=900_000, minors_cap_treatment="tiered", salary_retention_slots=2, contract_buyouts_enabled=True)
    assert loose.status_code == 200, loose.text
    body = loose.json()
    assert (body["draft_roster_target"], body["ir_salary_charge_pct"], body["salary_retention_slots"], body["contract_buyouts_enabled"]) == (5, 50, 2, True)
    stored = security_db.leagues.find_one({"_id": ObjectId(league)})
    assert stored["default_rookie_aav"] == 900_000 and stored["minors_cap_treatment"] == "tiered"
    audit = security_db.league_audit.find_one({"league_id": league, "action": "draft_salary_settings"})
    assert audit["changes"]["draft_roster_target"] == {"before": None, "after": 5} and audit["actor_id"] == private_team["owner"]["id"]
    security_db.league_audit.delete_many({"league_id": league})


def test_the_first_premium_feature_starts_one_trial_that_later_toggles_never_restart(private_team, security_db):
    league, headers = private_team["league_id"], private_team["owner"]["headers"]
    reset(security_db, league)
    assert "premium_trial_started_at" not in security_db.leagues.find_one({"_id": ObjectId(league)})
    cap(headers, league, minors_enabled=True)
    started = security_db.leagues.find_one({"_id": ObjectId(league)})["premium_trial_started_at"]
    assert started
    cap(headers, league, minors_enabled=False)
    cap(headers, league, salary_cap_enabled=True, salary_cap=80_000_000)
    assert security_db.leagues.find_one({"_id": ObjectId(league)})["premium_trial_started_at"] == started, "the trial is anchored to its first activation"
    reset(security_db, league)
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"premium": True}})
    cap(headers, league, minors_enabled=True)
    assert "premium_trial_started_at" not in security_db.leagues.find_one({"_id": ObjectId(league)}), "a paid league never starts a trial"


def test_only_commissioners_and_platform_admins_on_sandbox_leagues_may_change_cap_settings(private_team, security_users, security_db):
    league = private_team["league_id"]
    reset(security_db, league)
    assert cap(security_users()["headers"], league, minors_enabled=True).status_code == 403
    assert cap(private_team["owner"]["headers"], str(ObjectId()), minors_enabled=True).status_code == 404
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    admin = {"Authorization": f"Bearer {token}"}
    assert cap(admin, league, minors_enabled=True).status_code == 403, "platform admins cannot edit real leagues"
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"is_test_sandbox": True}})
    assert cap(admin, league, minors_enabled=True).status_code == 200
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$unset": {"is_test_sandbox": ""}})
