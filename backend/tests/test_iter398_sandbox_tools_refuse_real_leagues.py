"""Sandbox tools are for sandbox leagues only: even a platform admin cannot run them on a real league or one that does not exist."""
import os

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}

TOOLS = [
    ("POST", "add-test-user", "Test sandbox league not found"), ("POST", "add-test-users", "Test sandbox league not found"),
    ("DELETE", "", "Test sandbox league not found"),
    ("GET", "status", "Not a sandbox league"), ("GET", "playoff-bracket", "Not a sandbox league"),
    ("POST", "simulate-draft", "only available on sandbox"), ("POST", "simulate-week", "only available on sandbox"),
    ("POST", "simulate-to-week", "only available on sandbox"), ("POST", "seed-playoffs", "only available on sandbox"),
    ("POST", "bulk-sign-contracts", "only available on sandbox"), ("POST", "seed-stats", "only available on sandbox"),
    ("POST", "roll-to-next-season", "only available on sandbox"), ("POST", "reset-simulation", "only available on sandbox"),
]


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def run(admin, method, league, tool):
    return requests.request(method, f"{API_URL}/api/admin/test-sandbox/leagues/{league}" + (f"/{tool}" if tool else ""), headers=admin, json={} if method != "GET" else None, timeout=60)


@pytest.mark.parametrize("method,tool,message", TOOLS)
def test_a_missing_league_is_not_found(admin, method, tool, message):
    refused = run(admin, method, str(ObjectId()), tool)
    assert refused.status_code == 404 and refused.json()["detail"] in ("League not found", "Test sandbox league not found")


@pytest.mark.parametrize("method,tool,message", TOOLS)
def test_a_real_league_is_never_touched_by_a_sandbox_tool(admin, private_team, security_db, method, tool, message):
    league = private_team["league_id"]
    before = (security_db.leagues.find_one({"_id": ObjectId(league)}), security_db.teams.count_documents({"league_id": league}), security_db.matchups.count_documents({"league_id": league}))
    refused = run(admin, method, league, tool)
    assert refused.status_code in (400, 404) and message in refused.json()["detail"]
    after = (security_db.leagues.find_one({"_id": ObjectId(league)}), security_db.teams.count_documents({"league_id": league}), security_db.matchups.count_documents({"league_id": league}))
    assert after == before, "the real league is exactly as it was"


def test_ordinary_users_cannot_use_any_sandbox_tool(private_team, security_users):
    ordinary = security_users()["headers"]
    for method, tool, _ in TOOLS:
        assert run(ordinary, method, private_team["league_id"], tool).status_code in (401, 403)
