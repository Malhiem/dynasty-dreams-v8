"""The admin dashboard's "new this week" figures and signup chart must include users, leagues, trades and activity created just now."""
import os
from datetime import datetime, timedelta, timezone

import requests

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


def metrics():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return requests.get(f"{API_URL}/api/admin/platform/metrics", headers={"Authorization": f"Bearer {token}"}, timeout=30).json()


def test_new_users_leagues_trades_and_activity_show_up_in_this_weeks_figures_and_todays_chart_point(security_users, security_db):
    before = metrics()
    security_users()
    security_users()
    now = datetime.now(timezone.utc)
    league = security_db.leagues.insert_one({"name": "TEST_metrics_league", "created_at": now}).inserted_id
    year_old = now - timedelta(days=400)
    security_db.leagues.insert_one({"name": "TEST_metrics_old_league", "created_at": year_old})
    trades = security_db.trades.insert_many([{"league_id": "m", "created_at": now}, {"league_id": "m", "created_at": now.isoformat()}, {"league_id": "m", "created_at": year_old.isoformat()}]).inserted_ids
    feed = security_db.activity_feed.insert_one({"league_id": "m", "event_type": "x", "created_at": now}).inserted_id
    try:
        after = metrics()
        gained = lambda key: after["this_week"][key] - before["this_week"][key]
        assert gained("new_users") >= 2 and gained("new_leagues") == 1 and gained("trades") == 2 and gained("transactions") == 1
        today = lambda m, key: m["timeseries_14d"][-1][key]
        assert today(after, "new_users") - today(before, "new_users") >= 2 and today(after, "new_leagues") - today(before, "new_leagues") == 1
        assert after["counts"]["leagues"] - before["counts"]["leagues"] == 2, "all-time totals still include the old league"
    finally:
        security_db.leagues.delete_many({"name": {"$in": ["TEST_metrics_league", "TEST_metrics_old_league"]}})
        security_db.trades.delete_many({"_id": {"$in": trades}})
        security_db.activity_feed.delete_one({"_id": feed})
