"""The crash reports sent by the web app: anyone can file one, they are trimmed to a safe size, and only platform admins read them."""
import os
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"headers": {"Authorization": f"Bearer {token}"}}


@pytest.fixture
def marker(security_db):
    tag = f"iter413-{uuid.uuid4().hex[:8]}"
    yield tag
    security_db.client_errors.delete_many({"app_version": tag})


def report(body, user=None):
    return requests.post(f"{API_URL}/api/client-errors", json=body, headers=(user or {}).get("headers"), timeout=20)


def test_an_anonymous_visitor_can_report_a_crash_and_an_empty_report_is_accepted(marker, security_db):
    sent = report({"message": "boom", "stack": "at Foo", "url": "https://x.test/", "app_version": marker})
    assert sent.status_code == 200 and sent.json()["ok"] is True
    row = security_db.client_errors.find_one({"_id": ObjectId(sent.json()["id"])})
    assert row["message"] == "boom" and row["user_id"] is None and row["user_email"] is None and row["created_at"]
    assert report({}).json()["ok"] is True
    assert report({"breadcrumbs": "not-a-list"}).status_code == 422
    security_db.client_errors.delete_many({"message": None, "stack": None, "url": None})


def test_a_signed_in_report_names_the_user_and_oversized_fields_are_trimmed(marker, security_users, security_db):
    user = security_users()
    huge = "x" * 40_000
    sent = report({"message": huge, "stack": huge, "component_stack": huge, "url": huge, "user_agent": huge, "app_version": marker,
                   "breadcrumbs": [{"n": "y" * 3000} for _ in range(60)]}, user)
    row = security_db.client_errors.find_one({"_id": ObjectId(sent.json()["id"])})
    assert row["user_id"] == user["id"] and row["user_email"] == user["email"]
    assert len(row["message"]) <= 8_000 and row["message"].endswith("…[truncated]")
    assert len(row["url"]) <= 512 and len(row["user_agent"]) <= 512
    assert len(row["breadcrumbs"]) == 25
    assert row["stack"].endswith("…[oversized]") and len(row["stack"]) == 8_000 + len("…[oversized]") and len(row["component_stack"]) <= 1_000, "an exotic report is cut down to a safe size"


def test_only_platform_admins_read_the_reports_and_the_page_size_is_bounded(marker, admin, security_users, security_db):
    for n in range(3):
        report({"message": f"error {n}", "app_version": marker})
    assert requests.get(f"{API_URL}/api/client-errors", timeout=20).status_code in (401, 403)
    assert requests.get(f"{API_URL}/api/client-errors", headers=security_users()["headers"], timeout=20).status_code == 403
    page = requests.get(f"{API_URL}/api/client-errors", headers=admin["headers"], params={"limit": 2, "skip": 1}, timeout=20).json()
    assert page["limit"] == 2 and page["skip"] == 1 and len(page["errors"]) == 2 and page["total"] >= 3
    assert all(isinstance(e["_id"], str) for e in page["errors"])
    clamped = requests.get(f"{API_URL}/api/client-errors", headers=admin["headers"], params={"limit": 100000, "skip": -5}, timeout=20).json()
    assert clamped["limit"] == 200 and clamped["skip"] == 0
