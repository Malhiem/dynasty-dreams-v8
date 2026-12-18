"""Platform admin tools: database hygiene, uptime and goalie-streaming reports, prospect pool stats, lottery date."""
from datetime import datetime, timedelta, timezone
import uuid

import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401


def _call(method, path, headers=None, **kwargs):
    return getattr(requests, method)(f"{API_URL}/api{path}", headers=headers or {}, timeout=60, **kwargs)


def test_hygiene_report_and_sweep_are_for_platform_admins_only(security_users):
    user = security_users()["headers"]
    for method, path in (("get", "/admin/db-hygiene/report"), ("post", "/admin/db-hygiene/sweep")):
        assert _call(method, path).status_code == 401
        assert _call(method, path, user).status_code == 403


def test_the_hygiene_sweep_removes_test_rows_with_their_dependents_and_keeps_real_ones(security_db):
    tag = uuid.uuid4().hex[:8]
    admin = admin_headers()
    junk_player = security_db.players.insert_one({"name": f"TestPlayer {tag}", "position": "C"}).inserted_id
    real_player = security_db.players.insert_one({"name": f"Real Skater {tag}", "position": "C"}).inserted_id
    commissioner = security_db.users.insert_one({"email": f"hyg_{tag}@keep.example.org", "username": f"hyg_{tag}"}).inserted_id
    junk_league = security_db.leagues.insert_one({"name": f"TEST_iter316_{tag}", "commissioner_id": str(commissioner)}).inserted_id
    real_league = security_db.leagues.insert_one({"name": f"Hygiene keeper {tag}", "commissioner_id": str(commissioner)}).inserted_id
    junk_team = security_db.teams.insert_one({"league_id": str(junk_league), "name": "gone", "roster": [str(junk_player), str(real_player)]}).inserted_id
    keep_team = security_db.teams.insert_one({"league_id": str(real_league), "name": "stays", "roster": [str(junk_player), str(real_player)]}).inserted_id
    security_db.waiver_claims.insert_one({"league_id": str(junk_league), "status": "pending"})
    # The test conftest tags every inserted row as a test seed; the "real" rows must not carry that tag.
    for coll, ids in ((security_db.players, [real_player]), (security_db.users, [commissioner]), (security_db.leagues, [real_league]),
                      (security_db.teams, [keep_team])):
        coll.update_many({"_id": {"$in": ids}}, {"$unset": {"_test_seed": ""}})
    zombie = security_db.drafts.insert_one({"league_id": str(real_league), "status": "active", "team_abbrs": []}).inserted_id
    try:
        before = _call("get", "/admin/db-hygiene/report", admin).json()
        assert before["polluting_players"] >= 1 and before["ephemeral_leagues"] >= 1 and before["zombie_drafts"] >= 1
        assert before["total_users"] >= 1 and set(before) >= {"orphan_leagues", "orphan_teams", "test_users", "total_teams"}
        swept = _call("post", "/admin/db-hygiene/sweep", admin)
        assert swept.status_code == 200, swept.text
        body = swept.json()
        assert body["ran_by"] and body["deletions"]["players"] >= 1 and body["deletions"]["leagues"] >= 1
        assert body["after"]["polluting_players"] == 0 and body["after"]["ephemeral_leagues"] == 0
        assert not security_db.players.find_one({"_id": junk_player})
        assert not security_db.leagues.find_one({"_id": junk_league})
        assert not security_db.teams.find_one({"_id": junk_team})
        assert not security_db.waiver_claims.find_one({"league_id": str(junk_league)})
        assert security_db.players.find_one({"_id": real_player}) and security_db.leagues.find_one({"_id": real_league})
        kept = security_db.teams.find_one({"_id": keep_team})
        assert kept and kept["roster"] == [str(real_player)]  # the removed player is pulled from rosters
        assert not security_db.drafts.find_one({"_id": zombie, "status": "active"})
        audit = security_db.admin_user_actions.find_one({"action": "db_hygiene_sweep"}, sort=[("ts", -1)])
        assert audit["metadata"]["deletions"] == body["deletions"]
    finally:
        security_db.players.delete_many({"_id": {"$in": [junk_player, real_player]}})
        security_db.leagues.delete_many({"_id": {"$in": [junk_league, real_league]}})
        security_db.teams.delete_many({"_id": {"$in": [junk_team, keep_team]}})
        security_db.users.delete_one({"_id": commissioner})
        security_db.drafts.delete_one({"_id": zombie})
        security_db.admin_user_actions.delete_many({"action": "db_hygiene_sweep"})


def test_uptime_counts_recent_activity_and_needs_an_admin(security_db, security_users):
    now = datetime.now(timezone.utc)
    recent, old = now.isoformat(), (now - timedelta(days=3)).isoformat()
    security_db.waiver_runs.insert_many([{"ts": recent, "tag": "i316"}, {"ts": old, "tag": "i316"}])
    security_db.user_login_audit.insert_one({"ts": recent, "tag": "i316"})
    try:
        base = _call("get", "/admin/platform/uptime", admin_headers()).json()
        assert base["waivers_24h"] >= 1 and base["logins_24h"] >= 1 and base["trades_24h"] >= 0 and base["now"]
        security_db.waiver_runs.delete_many({"tag": "i316", "ts": recent})
        assert _call("get", "/admin/platform/uptime", admin_headers()).json()["waivers_24h"] == base["waivers_24h"] - 1  # the 3-day-old run never counted
    finally:
        security_db.waiver_runs.delete_many({"tag": "i316"})
        security_db.user_login_audit.delete_many({"tag": "i316"})
    assert _call("get", "/admin/platform/uptime").status_code == 401
    assert _call("get", "/admin/platform/uptime", security_users()["headers"]).status_code == 403


def test_goalie_streaming_flags_teams_that_started_three_or_more_goalies(security_db, security_users):
    now = datetime.now(timezone.utc)
    stream, steady = f"stream-{uuid.uuid4().hex[:6]}", f"steady-{uuid.uuid4().hex[:6]}"
    def lineup(*goalies):
        return {g: {"slot": "G"} for g in goalies} | {"skater": {"slot": "C"}}
    security_db.activity_feed.insert_many([
        {"event_type": "lineup_set", "team_id": stream, "ts": (now - timedelta(days=1)).isoformat(), "lineup": lineup("g1")},
        {"event_type": "lineup_set", "team_id": stream, "ts": (now - timedelta(days=2)).isoformat(), "lineup": lineup("g2", "g3")},
        {"event_type": "lineup_set", "team_id": steady, "ts": now.isoformat(), "lineup": lineup("g1", "g2")},
        {"event_type": "lineup_set", "ts": now.isoformat(), "lineup": lineup("g1", "g2", "g3")},  # no team
        {"event_type": "lineup_set", "team_id": "old-" + stream, "ts": (now - timedelta(days=20)).isoformat(), "lineup": lineup("g1", "g2", "g3")},
    ])
    admin = admin_headers()
    try:
        body = _call("get", "/admin/platform/hockey/goalie-streaming", admin).json()
        flagged = {t["team_id"]: t for t in body["flagged_teams"]}
        assert body["days"] == 7 and flagged[stream]["distinct_goalies_started"] == 3
        assert steady not in flagged and "old-" + stream not in flagged
        wide = _call("get", "/admin/platform/hockey/goalie-streaming", admin, params={"days": 30}).json()
        assert "old-" + stream in {t["team_id"] for t in wide["flagged_teams"]}
        assert _call("get", "/admin/platform/hockey/goalie-streaming", admin, params={"days": 0}).status_code == 422
        assert _call("get", "/admin/platform/hockey/goalie-streaming").status_code == 401
        assert _call("get", "/admin/platform/hockey/goalie-streaming", security_users()["headers"]).status_code == 403
    finally:
        security_db.activity_feed.delete_many({"team_id": {"$in": [stream, steady, "old-" + stream]}})
        security_db.activity_feed.delete_many({"event_type": "lineup_set", "team_id": {"$exists": False}})


def test_prospect_pool_stats_and_backfill_are_for_platform_admins(security_users):
    user = security_users()["headers"]
    assert _call("get", "/admin/prospects/stats").status_code == 401
    assert _call("get", "/admin/prospects/stats", user).status_code == 403
    assert _call("post", "/admin/prospects/backfill", json={}).status_code == 401
    assert _call("post", "/admin/prospects/backfill", user, json={}).status_code == 403
    assert _call("post", "/admin/prospects/backfill", admin_headers(), json={"years": ["nope"]}).status_code == 422
    stats = _call("get", "/admin/prospects/stats", admin_headers())
    assert stats.status_code == 200 and isinstance(stats.json(), dict)


def test_the_system_lottery_date_can_be_set_read_back_and_cleared(security_db, security_users):
    admin = admin_headers()
    original = security_db.system_settings.find_one({"_id": "draft_lottery"})
    try:
        assert _call("get", "/admin/draft-lottery-date").status_code == 401
        assert _call("get", "/admin/draft-lottery-date", security_users()["headers"]).status_code == 403
        assert _call("put", "/admin/draft-lottery-date", security_users()["headers"], json={"nhl_lottery_date": "2027-04-28"}).status_code == 403
        assert _call("put", "/admin/draft-lottery-date", admin, json={"nhl_lottery_date": " 2027-04-28 "}).json() == {"ok": True, "nhl_lottery_date": "2027-04-28"}
        assert _call("get", "/admin/draft-lottery-date", admin).json() == {"nhl_lottery_date": "2027-04-28"}
        assert _call("put", "/admin/draft-lottery-date", admin, json={"nhl_lottery_date": "  "}).json()["nhl_lottery_date"] is None
        assert _call("get", "/admin/draft-lottery-date", admin).json() == {"nhl_lottery_date": None}
    finally:
        security_db.system_settings.delete_one({"_id": "draft_lottery"})
        if original:
            security_db.system_settings.insert_one(original)
