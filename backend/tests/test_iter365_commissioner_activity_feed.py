"""The platform admin's feed of commissioner overrides: events merged newest first, aggregates from the daily rollup, and a gap-free trend."""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def feed(headers, **params):
    return requests.get(f"{API_URL}/api/admin/commissioner-activity", headers=headers, params=params, timeout=30)


def test_only_a_platform_admin_can_read_the_feed(security_users):
    assert requests.get(f"{API_URL}/api/admin/commissioner-activity", timeout=10).status_code == 401
    assert feed(security_users()["headers"]).status_code == 403


def test_overrides_are_merged_newest_first_and_totals_come_from_the_daily_rollup(admin, security_db, security_users):
    commissioner = security_users()
    league = str(security_db.leagues.insert_one({"name": "Override League"}).inserted_id)
    tag = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)
    security_db.draft_undo_audit.insert_one({"league_id": league, "undone_at": (now - timedelta(hours=2)).isoformat(), "commissioner_id": commissioner["id"], "commissioner_name": "Commish " + tag,
                                             "reason": "Wrong pick", "pick_number": 4, "cascade": True, "removed_count": 2, "on_the_clock_after": "Team 4",
                                             "removed_picks": [{"player": {"name": "Undone Player"}, "team": "Team 3"}, {"player": "bare string"}]})
    security_db.draft_undo_audit.insert_one({"league_id": league, "undone_at": (now - timedelta(hours=5)).isoformat(), "removed_picks": []})
    security_db.commissioner_pings.insert_one({"league_id": league, "created_at": (now - timedelta(hours=1)).isoformat(), "commissioner_id": commissioner["id"], "target_user_id": "u1",
                                               "target_team_name": "Sleepy FC", "draft_id": "d1", "channels_fired": ["push", "email"], "custom_message": "You are on the clock"})
    security_db.commissioner_pings.insert_one({"league_id": str(ObjectId()), "created_at": (now - timedelta(hours=3)).isoformat(), "commissioner_id": "not-an-object-id"})
    day = now.date().isoformat()
    security_db.commissioner_activity_daily.insert_many([
        {"day": day, "kind": "league", "id": league, "name": "Override League", "undos": 5, "pings": 4},
        {"day": (now - timedelta(days=1)).date().isoformat(), "kind": "league", "id": league, "name": "Override League", "undos": 1, "pings": 0},
        {"day": day, "kind": "commissioner", "id": commissioner["id"], "name": "Commish " + tag, "undos": 5, "pings": 4},
    ])
    try:
        body = feed(admin, days=3, limit=5).json()
        mine = [e for e in body["events"] if e["league_id"] == league]
        assert [e["type"] for e in mine] == ["owner_ping", "pick_undo", "pick_undo"]
        ping = mine[0]
        assert ping["detail"]["target_team_name"] == "Sleepy FC" and ping["detail"]["channels_fired"] == ["push", "email"] and ping["reason"] == "You are on the clock"
        assert ping["commissioner"]["name"] and ping["league_name"] == "Override League"
        undo = next(e for e in mine if e["type"] == "pick_undo" and e["reason"] == "Wrong pick")
        assert undo["detail"] == {"pick_number": 4, "removed_count": 2, "cascade": True, "player_name": "Undone Player", "team": "Team 3", "on_the_clock_after": "Team 4"}
        assert undo["commissioner"] == {"id": commissioner["id"], "name": "Commish " + tag}
        assert [e["at"] for e in body["events"]] == sorted((e["at"] for e in body["events"]), reverse=True)
        stray = next(e for e in body["events"] if e["type"] == "owner_ping" and e["commissioner"]["id"] == "not-an-object-id")
        assert stray["commissioner"]["name"] == "Commissioner" and stray["league_name"] == "(unknown league)"
        aggregates = body["aggregates"]
        assert aggregates["source"] == "rollup"
        league_row = next(r for r in aggregates["by_league"] if r["id"] == league)
        assert league_row == {"id": league, "name": "Override League", "undos": 6, "pings": 4, "total": 10}
        assert any(r["id"] == commissioner["id"] and r["total"] == 9 for r in aggregates["by_commissioner"])
        assert aggregates["totals"]["total"] >= 10
        assert len(body["trend"]) == 3 and body["trend"][-1]["day"] == day and body["trend"][-1]["total"] >= 9
        assert [t["day"] for t in body["trend"]] == sorted(t["day"] for t in body["trend"])
        clamped = feed(admin, days=0, limit=0).json()
        assert clamped["window_days"] == 1 and clamped["count"] <= 1
        assert feed(admin, days=9999).json()["window_days"] == 365
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(league)})
        security_db.draft_undo_audit.delete_many({"league_id": league})
        security_db.commissioner_pings.delete_many({"commissioner_id": {"$in": [commissioner["id"], "not-an-object-id"]}})
        security_db.commissioner_activity_daily.delete_many({"id": {"$in": [league, commissioner["id"]]}})
