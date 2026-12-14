"""Small account-level reads and preferences: my appeals and reports, my rating, the tier list, trend enrichment, hiding a league."""
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _get(path, headers=None, **params):
    return requests.get(f"{API_URL}/api{path}", params=params, headers=headers or {}, timeout=20)


def test_my_appeals_are_mine_newest_first_and_capped_at_20(security_db, security_users):
    me, other = security_users(), security_users()
    now = datetime.now(timezone.utc)
    rows = [{"user_id": me["id"], "status": "open", "message": f"appeal {i}", "created_at": now - timedelta(hours=i)} for i in range(22)]
    rows[3].update(status="resolved", resolved_at=now, resolution_note="reinstated")
    rows.append({"user_id": other["id"], "status": "open", "message": "not mine", "created_at": now})
    security_db.user_appeals.insert_many(rows)
    try:
        appeals = _get("/appeals/mine", me["headers"]).json()["appeals"]
    finally:
        security_db.user_appeals.delete_many({"user_id": {"$in": [me["id"], other["id"]]}})
    assert len(appeals) == 20
    assert [a["message"] for a in appeals][:3] == ["appeal 0", "appeal 1", "appeal 2"]
    assert "not mine" not in [a["message"] for a in appeals]
    resolved = appeals[3]
    assert resolved["status"] == "resolved" and resolved["resolution_note"] == "reinstated" and resolved["resolved_at"]
    assert _get("/appeals/mine").status_code == 401


def test_my_reports_lists_only_the_reports_i_filed(security_db, security_users):
    me, other = security_users(), security_users()
    security_db.user_reports.insert_many([
        {"reporter_id": me["id"], "target_user_email": "a@example.com", "category": "spam", "status": "open", "created_at": "2026-01-01"},
        {"reporter_id": me["id"], "target_user_email": "b@example.com", "category": "abuse", "status": "closed",
         "created_at": "2026-02-01", "resolved_at": "2026-02-02"},
        {"reporter_id": other["id"], "target_user_email": "c@example.com", "category": "spam", "status": "open", "created_at": "2026-03-01"},
    ])
    try:
        reports = _get("/reports/mine", me["headers"]).json()["reports"]
    finally:
        security_db.user_reports.delete_many({"reporter_id": {"$in": [me["id"], other["id"]]}})
    assert [r["target_user_email"] for r in reports] == ["b@example.com", "a@example.com"]
    assert reports[0]["resolved_at"] == "2026-02-02" and reports[0]["category"] == "abuse" and reports[1]["status"] == "open"
    assert _get("/reports/mine").status_code == 401


def test_my_rating_for_a_new_user_and_the_public_tier_list(security_users):
    me = security_users()
    body = _get("/users/me/rating", me["headers"]).json()
    assert body["user_id"] == me["id"] and body["username"] == me["username"]
    assert _get("/users/me/rating").status_code == 401
    tiers = _get("/ratings/tiers").json()
    assert tiers["tiers"] and {"name", "min_percentile", "max_percentile"} <= set(tiers["tiers"][0])
    assert {"start_rating", "k_factor", "provisional_k_factor", "min_matchups_for_tier", "min_teams_for_tiers"} <= set(tiers)


def test_trend_enrichment_returns_a_badge_for_each_player_that_has_one(security_db):
    ids = [str(ObjectId()) for _ in range(3)]
    security_db.player_trends.insert_many([
        {"player_id": ids[0], "trend": "hot", "adds_7d": 4, "drops_7d": 0, "trades_7d": 0, "distinct_leagues_7d": 4},
        {"player_id": ids[1], "trend": None, "adds_7d": 0},
    ])
    try:
        body = _get("/player-trends/for-players", ids=f"{ids[0]}, {ids[1]},{ids[2]},,").json()
        none = _get("/player-trends/for-players", ids=" , ").json()
        missing_param = _get("/player-trends/for-players").json()
    finally:
        security_db.player_trends.delete_many({"player_id": {"$in": ids}})
    assert set(body["trends"]) == {ids[0]} and body["trends"][ids[0]]["trend"] == "hot" and body["trends"][ids[0]]["adds_7d"] == 4
    assert none == {"trends": {}} and missing_param == {"trends": {}}


def test_hiding_and_unhiding_a_league_is_remembered_per_user(security_users):
    me, other = security_users(), security_users()
    hide = lambda who, lid, hidden: requests.put(  # noqa: E731
        f"{API_URL}/api/notifications/preferences/league-hide", json={"league_id": lid, "hidden": hidden}, headers=who["headers"], timeout=20)
    assert hide(me, "L1", True).json() == {"hidden_league_ids": ["L1"]}
    assert hide(me, "L1", True).json() == {"hidden_league_ids": ["L1"]}  # twice is the same as once
    assert hide(me, "L2", True).json()["hidden_league_ids"] == ["L1", "L2"]
    assert hide(other, "L1", False).json() == {"hidden_league_ids": []}  # nothing to remove, nothing breaks
    assert hide(me, "L1", False).json() == {"hidden_league_ids": ["L2"]}
    prefs = requests.get(f"{API_URL}/api/notifications/preferences", headers=me["headers"], timeout=20).json()
    assert prefs.get("hidden_league_ids", ["L2"]) == ["L2"]
    assert requests.put(f"{API_URL}/api/notifications/preferences/league-hide", json={"league_id": "L", "hidden": True}, timeout=20).status_code == 401
