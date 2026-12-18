"""Draft settings routes answer a missing league with 404, and the upcoming-drafts picker lists live, dated and undated drafts."""
import os
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}
NO_LEAGUE = "000000000000000000000001"


@pytest.fixture
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"headers": {"Authorization": f"Bearer {token}"}}


def call(user, method, path, **kwargs):
    return requests.request(method, f"{API_URL}/api{path}", headers=user["headers"], timeout=20, **kwargs)


def test_every_draft_setting_answers_a_missing_league_with_404(admin):
    for method, path, body in (
        ("GET", f"/leagues/{NO_LEAGUE}/keeper-config", None),
        ("PUT", f"/leagues/{NO_LEAGUE}/keeper-config", {"config": {}}),
        ("GET", f"/leagues/{NO_LEAGUE}/expansion-config", None),
        ("PUT", f"/leagues/{NO_LEAGUE}/expansion-config", {"config": {}}),
        ("PUT", f"/leagues/{NO_LEAGUE}/next-draft-type", {"draft_type": "redraft"}),
        ("PUT", f"/leagues/{NO_LEAGUE}/first-draft-completed", {"completed": True}),
    ):
        answer = call(admin, method, path, **({"json": body} if body is not None else {}))
        assert answer.status_code == 404, f"{method} {path} answered {answer.status_code}"
    assert call(admin, "GET", f"/leagues/{NO_LEAGUE}/protection-list/status").status_code == 404
    assert call(admin, "GET", "/leagues/not-an-id/protection-list/status").status_code in (400, 404)
    assert call(admin, "GET", "/leagues/not-an-id/keeper-config").status_code in (400, 404)


def test_the_upcoming_drafts_picker_lists_live_dated_undated_and_unreadable_dates(private_team, security_db):
    league, owner = private_team["league_id"], private_team["owner"]
    now = datetime.now(timezone.utc)
    rows = {
        "live": {"status": "active", "scheduled_time": (now - timedelta(days=3)).isoformat(), "total_rounds": 5},
        "soon": {"status": "scheduled", "scheduled_time": (now + timedelta(days=2)).isoformat().replace("+00:00", "Z"), "total_rounds": 5},
        "far": {"status": "scheduled", "scheduled_time": (now + timedelta(days=200)).isoformat(), "total_rounds": 5},
        "past": {"status": "scheduled", "scheduled_time": (now - timedelta(days=5)).isoformat(), "total_rounds": 5},
        "undated": {"status": "scheduled", "total_rounds": 5},
        "garbled": {"status": "scheduled", "scheduled_time": "next tuesday", "total_rounds": 5},
        "stub": {"status": "scheduled"},
        "finished": {"status": "completed", "scheduled_time": now.isoformat(), "total_rounds": 5},
    }
    ids = {}
    try:
        for name, row in rows.items():
            ids[name] = str(security_db.drafts.insert_one({"league_id": league, "label": name, **row}).inserted_id)
        def listed(**params):
            body = call(owner, "GET", f"/leagues/{league}/upcoming-drafts", params=params).json()
            return {d["label"] for d in (body["drafts"] if isinstance(body, dict) else body)}
        assert listed() == {"live", "soon", "undated", "garbled"}
        assert listed(days=365) == {"live", "soon", "far", "undated", "garbled"}
    finally:
        security_db.drafts.delete_many({"league_id": league})
