"""Usage analytics: what a page view and an event record, what a member sees of their own activity, and the admin summaries.

Admin summaries count the whole database, so each test reads the figure, seeds its own rows and checks the change
rather than an absolute value.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401
from tests.http_test_auth import test_admin_headers as admin_headers

NOW = datetime.now(timezone.utc)


def _iso(delta):
    return (NOW - delta).isoformat()


def _url(path):
    return f"{API_URL}/api/analytics-ux{path}"


@pytest.fixture
def tag(security_db):
    """A unique path prefix for rows this test seeds, removed afterwards."""
    prefix = f"/probe-{uuid.uuid4().hex[:10]}"
    yield prefix
    security_db.analytics_pageviews.delete_many({"path": {"$regex": f"^{prefix}"}})
    security_db.analytics_events.delete_many({"props.probe": prefix})
    security_db.analytics_events.delete_many({"event_name": {"$regex": f"^{prefix.strip('/')}"}})


def _view(user_id, path, ts, session="s"):
    return {"user_id": user_id, "session_id": session, "path": path, "ts": ts}


# ── Ingestion ────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_page_view_from_a_signed_out_visitor_is_stored_without_a_user(security_db, tag):
    path = f"{tag}/{'x' * 300}"
    response = requests.post(_url("/pageview"), json={"path": path, "session_id": "s" * 100, "device": "d" * 50,
                                                      "ref_path": "/from"}, headers={"User-Agent": "probe-agent"}, timeout=20)
    assert response.json() == {"ok": True}
    row = security_db.analytics_pageviews.find_one({"path": {"$regex": f"^{tag}"}})
    assert row["user_id"] is None
    assert len(row["path"]) == 200 and len(row["session_id"]) == 64 and len(row["device"]) == 24
    assert row["ref_path"] == "/from" and row["ua"] == "probe-agent"


def test_a_page_view_from_a_signed_in_user_carries_their_id(security_db, security_users, tag):
    user = security_users()
    requests.post(_url("/pageview"), json={"path": f"{tag}/home"}, headers=user["headers"], timeout=20)
    assert security_db.analytics_pageviews.find_one({"path": f"{tag}/home"})["user_id"] == user["id"]


def test_a_page_view_with_a_bad_token_is_still_recorded_as_anonymous(security_db, tag):
    requests.post(_url("/pageview"), json={"path": f"{tag}/bad"}, headers={"Authorization": "Bearer nope"}, timeout=20)
    assert security_db.analytics_pageviews.find_one({"path": f"{tag}/bad"})["user_id"] is None


def test_events_need_a_login_and_a_name(security_db, security_users, tag):
    user = security_users()
    assert requests.post(_url("/event"), json={"event_name": "x"}, timeout=20).status_code == 401
    assert requests.post(_url("/event"), json={"event_name": "  "}, headers=user["headers"], timeout=20).status_code == 400
    name = tag.strip("/") + "-" + "n" * 100
    ok = requests.post(_url("/event"), json={"event_name": name, "props": {"probe": tag}}, headers=user["headers"], timeout=20)
    assert ok.json() == {"ok": True}
    row = security_db.analytics_events.find_one({"props.probe": tag})
    assert row["user_id"] == user["id"] and len(row["event_name"]) == 64


# ── A member's own activity ──────────────────────────────────────────────────────────────────────────────────

def test_my_activity_counts_views_sessions_and_the_streak(security_db, security_users, tag):
    user = security_users()
    uid = user["id"]
    security_db.analytics_pageviews.insert_many([
        _view(uid, f"{tag}/a", _iso(timedelta(minutes=5))),
        _view(uid, f"{tag}/a", _iso(timedelta(minutes=10))),          # same session as the one above
        _view(uid, f"{tag}/b", _iso(timedelta(hours=3))),              # a second session
        _view(uid, f"{tag}/b", _iso(timedelta(days=1, minutes=1))),    # yesterday (streak needs today too)
        _view(uid, f"{tag}/c", _iso(timedelta(days=40))),              # outside the window
        _view("someone-else", f"{tag}/a", _iso(timedelta(minutes=1))),
    ])
    body = requests.get(_url("/my-activity"), params={"days": 7}, headers=user["headers"], timeout=20).json()
    assert body["window_days"] == 7
    assert body["total_pageviews"] == 4
    assert body["sessions_this_week"] == 3
    assert body["top_paths"][0] == {"path": f"{tag}/a", "views": 2}
    assert body["streak_days"] >= 1


def test_my_activity_is_empty_for_a_new_user_and_checks_its_window(security_users):
    user = security_users()
    empty = requests.get(_url("/my-activity"), headers=user["headers"], timeout=20).json()
    assert empty == {"window_days": 7, "total_pageviews": 0, "sessions_this_week": 0, "top_paths": [], "streak_days": 0}
    assert requests.get(_url("/my-activity"), params={"days": 0}, headers=user["headers"], timeout=20).status_code == 422
    assert requests.get(_url("/my-activity"), params={"days": 31}, headers=user["headers"], timeout=20).status_code == 422
    assert requests.get(_url("/my-activity"), timeout=20).status_code == 401


# ── Admin summaries ──────────────────────────────────────────────────────────────────────────────────────────

ADMIN_ROUTES = ["/pageviews-summary", "/feature-adoption", "/onboarding-funnel", "/engagement-cadence"]


@pytest.mark.parametrize("path", ADMIN_ROUTES)
def test_admin_summaries_refuse_everyone_else(path, security_users):
    assert requests.get(_url(path), timeout=20).status_code == 401
    assert requests.get(_url(path), headers=security_users()["headers"], timeout=20).status_code == 403


@pytest.mark.parametrize("path,limit", [("/pageviews-summary", 90), ("/feature-adoption", 180),
                                         ("/onboarding-funnel", 365), ("/engagement-cadence", 180)])
def test_admin_summaries_check_their_window(path, limit):
    headers = admin_headers()
    assert requests.get(_url(path), params={"days": 0}, headers=headers, timeout=20).status_code == 422
    assert requests.get(_url(path), params={"days": limit + 1}, headers=headers, timeout=20).status_code == 422
    assert requests.get(_url(path), params={"days": limit}, headers=headers, timeout=20).status_code == 200


def test_pageviews_summary_ranks_paths_and_counts_daily_users(security_db, tag):
    headers = admin_headers()
    rows = []
    for i in range(30):  # more than 25 paths, so the least-visited list is filled too
        rows.append(_view(f"u{i % 3}", f"{tag}/p{i:02d}", _iso(timedelta(hours=1))))
    rows += [_view("u1", f"{tag}/p00", _iso(timedelta(hours=2))), _view(None, f"{tag}/p00", _iso(timedelta(hours=2)))]
    security_db.analytics_pageviews.insert_many(rows)
    body = requests.get(_url("/pageviews-summary"), params={"days": 7}, headers=headers, timeout=20).json()
    assert body["window_days"] == 7 and body["total_views"] >= 32
    mine = {r["path"]: r for r in body["top_paths"] if r["path"].startswith(tag)}
    assert mine[f"{tag}/p00"]["views"] == 3
    assert mine[f"{tag}/p00"]["unique_users"] == 3  # u0, u1 and the signed-out visitor (a None counts as one)
    assert body["top_paths"][0]["views"] >= body["top_paths"][-1]["views"]
    assert body["dau_series"] and set(body["dau_series"][0]) == {"day", "dau"}
    assert body["least_paths"], "30 paths fill the least-visited list"


def test_feature_adoption_counts_who_found_used_and_came_back(security_db, security_users):
    headers = admin_headers()
    first, second = security_users(), security_users()

    def trade_block():
        data = requests.get(_url("/feature-adoption"), params={"days": 30}, headers=headers, timeout=20).json()
        return next(f for f in data["features"] if f["feature"] == "trade_block"), data

    before, _ = trade_block()
    security_db.analytics_pageviews.insert_many([_view(first["id"], "/trade-block", _iso(timedelta(hours=1))),
                                                  _view(second["id"], "/trade-block", _iso(timedelta(hours=1)))])
    events = [{"user_id": first["id"], "event_name": "trade_block_post", "ts": _iso(timedelta(hours=1)), "props": {}},
              {"user_id": first["id"], "event_name": "trade_block_post", "ts": _iso(timedelta(hours=2)), "props": {}},
              {"user_id": second["id"], "event_name": "trade_block_post", "ts": _iso(timedelta(hours=1)), "props": {}}]
    inserted = security_db.analytics_events.insert_many(events).inserted_ids
    try:
        after, data = trade_block()
    finally:
        security_db.analytics_events.delete_many({"_id": {"$in": inserted}})
        security_db.analytics_pageviews.delete_many({"user_id": {"$in": [first["id"], second["id"]]}})
    assert after["discovered"] - before["discovered"] == 2
    assert after["used"] - before["used"] == 2
    assert after["returned"] - before["returned"] == 1  # only the first user posted twice
    assert {f["feature"] for f in data["features"]} == {"league_history", "live_scoring", "trade_block", "forum", "draft_room"}
    assert data["total_users"] >= 2 and 0 <= after["used_pct"] <= 100


def test_onboarding_funnel_counts_each_stage(security_db, security_users, private_team=None):
    headers = admin_headers()

    def funnel():
        data = requests.get(_url("/onboarding-funnel"), params={"days": 60}, headers=headers, timeout=20).json()
        return data, {s["stage"]: s["users"] for s in data["stages"]}

    base_data, base = funnel()
    user = security_users()
    after_signup_data, after_signup = funnel()
    # registration stamps created_at, so the new account is a new user in the window
    assert after_signup["account_created"] - base["account_created"] == 1, "new accounts must show up in the funnel"
    security_db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"email_verified": True, "favourite_team": "EDM"}})
    team = security_db.teams.insert_one({"league_id": "funnel-probe", "name": "t", "owner_id": user["id"],
                                         "lineup": {"p1": {"section": "active", "slot": "C"}}}).inserted_id
    try:
        data, stages = funnel()
    finally:
        security_db.teams.delete_one({"_id": team})
    assert [s["stage"] for s in data["stages"]] == ["account_created", "email_verified", "profile_setup",
                                                     "joined_league", "first_lineup_set"]
    for stage in ("email_verified", "profile_setup", "joined_league", "first_lineup_set"):
        assert stages[stage] - after_signup[stage] == 1, stage
    assert data["stages"][0]["pct_of_total"] == 100.0
    assert all(0 <= s["pct_of_total"] <= 100 for s in data["stages"])


def test_engagement_cadence_splits_sessions_at_a_thirty_minute_gap(security_db, security_users, tag):
    headers = admin_headers()
    one, two = security_users(), security_users()
    before = requests.get(_url("/engagement-cadence"), params={"days": 30}, headers=headers, timeout=20).json()
    security_db.analytics_pageviews.insert_many([
        _view(one["id"], f"{tag}/1", _iso(timedelta(hours=5))),
        _view(one["id"], f"{tag}/2", _iso(timedelta(hours=5) - timedelta(minutes=10))),   # same session
        _view(one["id"], f"{tag}/3", _iso(timedelta(hours=2))),                           # a new session
        _view(two["id"], f"{tag}/4", _iso(timedelta(hours=1))),
        _view(two["id"], f"{tag}/5", "not a timestamp"),                                  # skipped, not fatal
    ])
    after = requests.get(_url("/engagement-cadence"), params={"days": 30}, headers=headers, timeout=20).json()
    assert after["active_user_count"] - before["active_user_count"] == 2
    assert after["median_sessions_per_user_per_week"] >= 0 and after["median_session_length_seconds"] >= 0
    assert set(after) == {"window_days", "active_user_count", "median_sessions_per_user_per_week",
                          "median_session_length_seconds"}
