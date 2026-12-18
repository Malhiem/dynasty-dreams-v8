"""With no daily rollup yet, the platform admin's commissioner-override totals are counted straight from the audit rows."""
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


def test_without_a_rollup_the_totals_are_counted_from_undo_and_ping_rows(admin, security_db, security_users):
    commissioner = security_users()
    tag = uuid.uuid4().hex[:6]
    league = str(security_db.leagues.insert_one({"name": f"Live Scan {tag}"}).inserted_id)
    now = datetime.now(timezone.utc)
    stamp = (now - timedelta(hours=1)).isoformat()
    security_db.draft_undo_audit.insert_many([
        {"league_id": league, "undone_at": stamp, "commissioner_id": commissioner["id"], "commissioner_name": f"Boss {tag}", "removed_picks": []},
        {"league_id": league, "undone_at": stamp, "commissioner_id": commissioner["id"], "commissioner_name": f"Boss {tag}", "removed_picks": []},
        {"league_id": None, "undone_at": stamp, "removed_picks": []},
    ])
    security_db.commissioner_pings.insert_many([
        {"league_id": league, "created_at": stamp, "commissioner_id": commissioner["id"]},
        {"league_id": league, "created_at": stamp, "commissioner_id": "not-an-object-id"},
        {"league_id": league, "created_at": stamp},
    ])
    parked = list(security_db.commissioner_activity_daily.find({}))
    security_db.commissioner_activity_daily.delete_many({})
    try:
        body = requests.get(f"{API_URL}/api/admin/commissioner-activity", headers=admin, params={"days": 2}, timeout=30).json()
        aggregates = body["aggregates"]
        assert aggregates["source"] == "live_scan_fallback"
        league_row = next(r for r in aggregates["by_league"] if r["id"] == league)
        assert league_row == {"id": league, "name": f"Live Scan {tag}", "undos": 2, "pings": 3, "total": 5}
        unknown = next(r for r in aggregates["by_league"] if r["id"] == "unknown")
        assert unknown["undos"] >= 1 and unknown["name"] == "(unknown league)"
        by_commissioner = {r["id"]: r for r in aggregates["by_commissioner"]}
        assert by_commissioner[commissioner["id"]]["undos"] == 2 and by_commissioner[commissioner["id"]]["pings"] == 1
        assert by_commissioner["not-an-object-id"]["name"] == "Commissioner" and by_commissioner["unknown"]["name"] in ("Commissioner", f"Boss {tag}")
        assert aggregates["totals"]["total"] >= 6 and [row["total"] for row in aggregates["by_league"]] == sorted((row["total"] for row in aggregates["by_league"]), reverse=True)
        assert len(body["trend"]) == 2 and all(day["total"] == 0 for day in body["trend"]), "the trend only comes from the rollup, so it is zero-filled here"
    finally:
        if parked:
            security_db.commissioner_activity_daily.insert_many(parked)
        security_db.draft_undo_audit.delete_many({"league_id": {"$in": [league, None]}, "undone_at": stamp})
        security_db.commissioner_pings.delete_many({"created_at": stamp})
        security_db.leagues.delete_one({"_id": ObjectId(league)})
