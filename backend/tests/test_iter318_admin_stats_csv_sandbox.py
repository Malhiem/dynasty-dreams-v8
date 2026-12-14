"""Site-admin tools: access to the stats routes, the CSV player import, and sandbox simulate-to-week.

The season-totals refresh and game catch-up call the live NHL API, so only their access rules are
exercised here (they must never be callable by anyone below senior admin).
"""
import uuid

import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401


def _call(method, path, headers=None, **kwargs):
    return getattr(requests, method)(f"{API_URL}/api{path}", headers=headers or {}, timeout=120, **kwargs)


def _with_tier(db, user, tier):
    db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"permission_tier": tier}})
    return user["headers"]


def test_stats_admin_routes_require_the_right_tier(security_users, security_db):
    plain, moderator, admin_tier = security_users(), security_users(), security_users()
    moderator_h = _with_tier(security_db, moderator, "moderator")
    admin_h = _with_tier(security_db, admin_tier, "admin")
    routes = [("get", "/admin/stats-status", "admin"), ("post", "/admin/season-totals/refresh", "senior_admin"),
              ("post", "/admin/game-catchup/run", "senior_admin")]
    for method, path, needed in routes:
        assert _call(method, path).status_code == 401, path
        assert _call(method, path, plain["headers"]).status_code == 403, path
        assert _call(method, path, moderator_h).status_code == 403, path
        if needed == "senior_admin":
            blocked = _call(method, path, admin_h)
            assert blocked.status_code == 403 and "senior admin" in blocked.text, path
    ok = _call("get", "/admin/stats-status", admin_h)
    assert ok.status_code == 200 and {"season_totals", "game_catchup", "warnings"} <= set(ok.json())
    assert _call("post", "/admin/game-catchup/run", admin_headers(), params={"max_days": 0}).status_code == 422
    assert _call("post", "/admin/game-catchup/run", admin_headers(), params={"max_days": 61}).status_code == 422


def test_stats_status_warns_when_games_failed_or_totals_are_missing(security_db):
    security_db.processed_games.insert_one({"state": "failed", "game_id": f"i318-{uuid.uuid4().hex[:6]}"})
    try:
        body = _call("get", "/admin/stats-status", admin_headers()).json()
        assert body["game_catchup"]["failed_games"] >= 1
        assert any("could not be fetched" in w for w in body["warnings"])
    finally:
        security_db.processed_games.delete_many({"game_id": {"$regex": "^i318-"}})


def _csv(rows):
    return {"file": ("players.csv", rows, "text/csv")}


def test_csv_import_adds_valid_rows_skips_comments_and_reports_bad_rows(security_db):
    tag = uuid.uuid4().hex[:8]
    csv_text = (
        "name,team,position,age,is_prospect\n"
        "# template hint row,,,,\n"
        f"TEST_i318 One {tag},TOR,C,24,no\n"
        f"TEST_i318 Two {tag},MTL,Q,24,no\n"       # bad position
        f"TEST_i318 Three {tag},BOS,D,abc,no\n"    # bad age
        f"TEST_i318 Four {tag},EDM,G,18,no\n"      # age out of range 15-60 is fine at 18
        ",,C,22,no\n"                              # no identity
        f"TEST_i318 Five {tag},VAN,W,30,maybe\n"   # bad flag
    )
    try:
        response = _call("post", "/admin/players/refresh/csv", admin_headers(), files=_csv(csv_text), params={"note": "i318"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "csv" and body["note"] == "i318" and body["upserted"] == 2
        assert len(body["errors"]) == 4
        assert any("invalid position" in e for e in body["errors"]) and any("must be numeric" in e for e in body["errors"])
        assert any("nhl_id OR" in e for e in body["errors"])
        names = {p["name"] for p in security_db.players.find({"name": {"$regex": tag}})}
        assert names == {f"TEST_i318 One {tag}", f"TEST_i318 Four {tag}"}
        # importing the same file again updates instead of duplicating
        again = _call("post", "/admin/players/refresh/csv", admin_headers(), files=_csv(csv_text)).json()
        assert again["upserted"] == 2 and security_db.players.count_documents({"name": {"$regex": tag}}) == 2
        assert security_db.player_admin_audit.find_one({"action": "refresh", "note": "i318"})
    finally:
        security_db.players.delete_many({"name": {"$regex": tag}})
        security_db.player_admin_audit.delete_many({"note": "i318"})


def test_player_refresh_routes_reject_the_wrong_caller_and_unsupported_sources(security_users):
    user = security_users()["headers"]
    files = _csv("name,team\nx,TOR\n")
    assert _call("post", "/admin/players/refresh", json={"source": "reseed"}).status_code == 401
    assert _call("post", "/admin/players/refresh", user, json={"source": "reseed"}).status_code == 403
    assert _call("post", "/admin/players/refresh/csv", files=files).status_code == 401
    assert _call("post", "/admin/players/refresh/csv", user, files=files).status_code == 403
    admin = admin_headers()
    assert _call("post", "/admin/players/refresh", admin, json={"source": "wat"}).status_code == 422
    csv_source = _call("post", "/admin/players/refresh", admin, json={"source": "csv"})
    assert csv_source.status_code == 400 and "csv/preview" in csv_source.text
    api_source = _call("post", "/admin/players/refresh", admin, json={"source": "nhl_api"})
    assert api_source.status_code == 400 and "sync" in api_source.text


def test_a_sandbox_league_can_be_simulated_forward_but_never_backwards():
    admin = admin_headers()
    created = _call("post", "/admin/test-sandbox/leagues", admin, json={"preset_key": "nhl_redraft_12", "num_teams": 4})
    assert created.status_code == 200, created.text
    league_id = created.json()["league_id"]
    url = f"/admin/test-sandbox/leagues/{league_id}/simulate-to-week"
    try:
        assert _call("post", url, json={"target_week": 2}).status_code == 401
        assert _call("post", f"/admin/test-sandbox/leagues/{ObjectId()}/simulate-to-week", admin, json={"target_week": 2}).status_code == 404
        assert _call("post", url, admin, json={}).status_code == 400
        undrafted = _call("post", url, admin, json={"target_week": 2})
        assert undrafted.status_code == 400 and "Draft not complete" in undrafted.text
        drafted = _call("post", f"/admin/test-sandbox/leagues/{league_id}/simulate-draft", admin, json={})
        assert drafted.status_code == 200, drafted.text
        forward = _call("post", url, admin, json={"target_week": 2})
        assert forward.status_code == 200, forward.text
        assert forward.json()["weeks_run"] == [1, 2] and len(forward.json()["teams"]) == 4
        backwards = _call("post", url, admin, json={"target_week": 2})
        assert backwards.status_code == 400 and "reset-simulation" in backwards.text
        more = _call("post", url, admin, json={"target_week": 3})
        assert more.status_code == 200 and more.json()["weeks_run"] == [3]
    finally:
        _call("delete", f"/admin/test-sandbox/leagues/{league_id}", admin)


def test_simulate_to_week_refuses_a_real_league(security_users, security_db):
    admin = admin_headers()
    league_id = str(security_db.leagues.insert_one({"name": "TEST_i318 real", "commissioner_id": "x"}).inserted_id)
    try:
        refused = _call("post", f"/admin/test-sandbox/leagues/{league_id}/simulate-to-week", admin, json={"target_week": 2})
        assert refused.status_code == 400 and "sandbox" in refused.text
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(league_id)})
