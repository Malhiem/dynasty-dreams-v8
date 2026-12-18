"""The commissioner's draft-ops panel (worker health, the clock, who is on it), the ping-an-offline-manager route and the overrides feed's access rules."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import draft_ops
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def iso(delta_seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_seconds)).isoformat()


def test_the_pick_clock_counts_down_from_the_pick_start_and_honours_a_shorter_personal_timer():
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    started = (now - timedelta(seconds=20)).isoformat()
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": started, "time_per_pick": 90}, now) == 70
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": started, "pick_time_seconds": 45}, now) == 25
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": started}, now) == 40, "60 seconds when nothing is configured"
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": started, "time_per_pick": 90, "personal_pick_timer_seconds": 30}, now) == 10
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": started, "time_per_pick": 90, "personal_pick_timer_seconds": 300}, now) == 70, "a longer personal timer never extends the pick"
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": started, "time_per_pick": 90, "personal_pick_timer_seconds": "soon"}, now) == 70
    assert draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": (now - timedelta(seconds=100)).isoformat(), "time_per_pick": 60}, now) == -40
    assert draft_ops._seconds_until_expiry({"status": "scheduled", "current_pick_started_at": started}, now) is None
    assert draft_ops._seconds_until_expiry({"status": "active"}, now) is None


def test_timestamps_are_read_as_utc_and_unreadable_ones_are_ignored():
    assert draft_ops._parse_iso("2026-12-16T12:00:00Z") == datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    assert draft_ops._parse_iso("2026-12-16T12:00:00") == datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    assert draft_ops._parse_iso("") is None and draft_ops._parse_iso(None) is None and draft_ops._parse_iso("soon") is None
    assert draft_ops._is_user_in_draft_room("d1", "") is False
    assert draft_ops._is_user_in_draft_room("d1", "nobody-connected") is False


def test_the_team_on_the_clock_is_resolved_with_its_owners_and_whether_the_team_is_ownerless():
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"ops_{uuid.uuid4().hex[:10]}"]
        try:
            owner = (await db.users.insert_one({"username": "owner_one", "email": "o@x.test"})).inserted_id
            co = (await db.users.insert_one({"email": "co@x.test"})).inserted_id
            team = (await db.teams.insert_one({"name": "On The Clock", "owner_id": str(owner), "co_owner_ids": [str(co), "not-an-object-id"], "admin_managed": True})).inserted_id
            empty = (await db.teams.insert_one({"name": "Nobody Home"})).inserted_id
            draft = {"_id": ObjectId(), "team_abbrs": ["AAA", "BBB"], "snake_draft": True, "current_pick": 1,
                     "team_map": {"AAA": {"id": str(team), "name": "Aaa FC"}, "BBB": {"id": str(empty), "name": "Bbb FC"}, "CCC": {"id": "bad-id"}}}
            first = await draft_ops._resolve_on_clock(db, draft)
            second = await draft_ops._resolve_on_clock(db, {**draft, "current_pick": 2})
            third = await draft_ops._resolve_on_clock(db, {**draft, "team_abbrs": ["CCC"], "current_pick": 1})
            return first, second, third, await draft_ops._resolve_on_clock(db, {**draft, "team_abbrs": []}), await draft_ops._resolve_on_clock(db, {**draft, "current_pick": 0})
        finally:
            await client.drop_database(db.name)
            client.close()
    first, second, third, none_teams, none_pick = asyncio.run(go())
    assert (first["abbr"], first["team_name"], first["admin_managed"], first["is_ownerless"]) == ("AAA", "Aaa FC", True, False)
    assert [(o["name"], o["online"]) for o in first["owners"]] == [("owner_one", False), ("co@x.test", False), ("unknown", False)]
    assert (second["abbr"], second["is_ownerless"], second["owners"]) == ("BBB", True, [])
    assert (third["abbr"], third["team_id"], third["is_ownerless"]) == ("CCC", "bad-id", False), "an unresolvable team is still named, but is not reported as ownerless"
    assert none_teams is None


def test_draft_ops_shows_worker_health_and_each_open_draft_with_its_progress(private_team, security_db, security_users):
    league, commissioner = private_team["league_id"], private_team["owner"]
    parked = {key: security_db[col].find_one({"_id": "latest"}) for key, col in (("a", "draft_autostart_runs"), ("t", "draft_pick_timer_runs"))}
    security_db.draft_autostart_runs.replace_one({"_id": "latest"}, {"_id": "latest", "finished_at": iso(-30), "counts": {"started": 1}, "error": None}, upsert=True)
    security_db.draft_pick_timer_runs.replace_one({"_id": "latest"}, {"_id": "latest", "finished_at": iso(-600), "error": None}, upsert=True)
    active = security_db.drafts.insert_one({"league_id": league, "name": "Live Draft", "status": "active", "scheduled_time": iso(-3600), "current_pick": 2, "total_rounds": 3, "snake_draft": True,
                                             "team_abbrs": ["AAA", "BBB"], "team_map": {"AAA": {"id": private_team["id"], "name": "Fixture"}, "BBB": {"id": "x"}},
                                             "picks": [{"player_id": "p1"}, {"player_id": None}], "time_per_pick": 60, "current_pick_started_at": iso(-10), "timer_paused": 1}).inserted_id
    plain = security_db.drafts.insert_one({"league_id": league, "status": "scheduled", "scheduled_time": iso(3600)}).inserted_id
    gone = security_db.drafts.insert_one({"league_id": league, "status": "archived", "scheduled_time": iso(7200)}).inserted_id
    try:
        outsider = security_users()
        assert requests.get(f"{API_URL}/api/leagues/{league}/draft-ops", headers=outsider["headers"], timeout=10).status_code == 403
        assert requests.get(f"{API_URL}/api/leagues/nope/draft-ops", headers=commissioner["headers"], timeout=10).status_code == 400
        assert requests.get(f"{API_URL}/api/leagues/{ObjectId()}/draft-ops", headers=commissioner["headers"], timeout=10).status_code == 404
        body = requests.get(f"{API_URL}/api/leagues/{league}/draft-ops", headers=commissioner["headers"], timeout=10).json()
        assert body["workers"]["autostart"]["healthy"] is True and body["workers"]["autostart"]["counts"] == {"started": 1}
        assert body["workers"]["pick_timer"]["healthy"] is False, "the timer worker should run every 15 seconds, not 10 minutes ago"
        assert [d["id"] for d in body["drafts"]] == [str(active), str(plain)], "archived drafts are left out and the earliest scheduled draft comes first"
        live, quiet = body["drafts"]
        assert (live["name"], live["picks_made"], live["total_picks"], live["team_count"], live["timer_paused"], live["missed_pick_action"]) == ("Live Draft", 1, 6, 2, True, "auto-select")
        assert 45 <= live["seconds_remaining"] <= 50 and live["on_clock"]["abbr"] == "BBB"
        assert (quiet["name"], quiet["total_picks"], quiet["seconds_remaining"], quiet["on_clock"], quiet["current_pick"]) == ("(unnamed draft)", None, None, None, 1)
    finally:
        security_db.drafts.delete_many({"_id": {"$in": [active, plain, gone]}})
        for key, col in (("a", "draft_autostart_runs"), ("t", "draft_pick_timer_runs")):
            security_db[col].delete_one({"_id": "latest"})
            if parked[key]:
                security_db[col].insert_one(parked[key])


def ping(headers, league, draft, user_id, **body):
    return requests.post(f"{API_URL}/api/leagues/{league}/drafts/{draft}/ping-owner", headers=headers, json={"user_id": user_id, **body}, timeout=15)


def test_a_commissioner_can_ping_an_owner_in_the_draft_once_every_five_minutes(private_team, security_db, security_users):
    league, commissioner, owner_team = private_team["league_id"], private_team["owner"], private_team["id"]
    manager = security_users()
    team = security_db.teams.insert_one({"league_id": league, "name": "Sleepy FC", "owner_id": manager["id"], "roster": []}).inserted_id
    draft = str(security_db.drafts.insert_one({"league_id": league, "name": "Ping Draft", "status": "active", "team_map": {"AAA": {"id": "bad-id"}, "BBB": {"id": str(ObjectId())}, "CCC": {"id": str(team), "name": "Sleepy"}, "DDD": {}}}).inserted_id)
    finished = str(security_db.drafts.insert_one({"league_id": league, "status": "completed"}).inserted_id)
    elsewhere = str(security_db.drafts.insert_one({"league_id": str(ObjectId()), "status": "active"}).inserted_id)
    try:
        assert ping(manager["headers"], league, draft, manager["id"]).status_code == 403, "managers cannot ping each other"
        assert ping(commissioner["headers"], "nope", draft, manager["id"]).status_code == 400
        assert ping(commissioner["headers"], str(ObjectId()), draft, manager["id"]).status_code == 404
        assert ping(commissioner["headers"], league, "nope", manager["id"]).status_code == 400
        assert ping(commissioner["headers"], league, elsewhere, manager["id"]).status_code == 404
        assert ping(commissioner["headers"], league, finished, manager["id"]).status_code == 400
        stranger = ping(commissioner["headers"], league, draft, commissioner["id"])
        assert stranger.status_code == 400 and "not an owner or co-owner" in stranger.json()["detail"], "only people with a team in the draft can be pinged"
        assert ping(commissioner["headers"], league, draft, manager["id"], message="x" * 201).status_code == 422

        sent = ping(commissioner["headers"], league, draft, manager["id"], message="  Wake up!  ")
        assert sent.status_code == 200, sent.text
        body = sent.json()
        assert body["ok"] and "in_app" in body["channels_fired"] and body["cooldown_seconds"] == 300 and body["next_ping_at"]
        notice = security_db.notifications.find_one({"user_id": manager["id"], "league_id": league})
        assert "Wake up!" in notice["message"] and "Sleepy" in notice["message"] and notice["link"] == "/draft-room" and notice["reason"]["custom_message"] == "Wake up!"
        audit = security_db.commissioner_pings.find_one({"draft_id": draft})
        assert audit["target_user_id"] == manager["id"] and audit["target_team_name"] == "Sleepy FC" and audit["custom_message"] == "Wake up!"
        again = ping(commissioner["headers"], league, draft, manager["id"])
        assert again.status_code == 429 and "Try again in" in again.json()["detail"]
    finally:
        security_db.drafts.delete_many({"_id": {"$in": [ObjectId(draft), ObjectId(finished), ObjectId(elsewhere)]}})
        security_db.teams.delete_one({"_id": team})
        security_db.notifications.delete_many({"user_id": manager["id"]})
        security_db.commissioner_pings.delete_many({"draft_id": draft})


def test_the_overrides_feed_is_open_to_league_members_but_not_outsiders(private_team, security_users):
    league = private_team["league_id"]
    outsider = security_users()
    url = f"{API_URL}/api/leagues/{league}/commissioner-overrides"
    assert requests.get(url, headers=outsider["headers"], timeout=10).status_code == 403
    assert requests.get(f"{API_URL}/api/leagues/nope/commissioner-overrides", headers=outsider["headers"], timeout=10).status_code == 400
    assert requests.get(f"{API_URL}/api/leagues/{ObjectId()}/commissioner-overrides", headers=outsider["headers"], timeout=10).status_code == 404
    assert requests.get(url, headers=private_team["owner"]["headers"], timeout=10).status_code == 200
