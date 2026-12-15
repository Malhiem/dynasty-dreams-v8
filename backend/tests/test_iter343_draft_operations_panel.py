"""The commissioner's draft operations panel: worker health, who is on the clock, nudging a manager, and the override feeds."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from routes import draft_ops
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

def now():
    return datetime.now(timezone.utc)      # read when used: a module-level value would be stale by the time a long run reaches these tests


iso = lambda dt: dt.isoformat()


def call(method, path, who=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=20, **kw)


# ---------------------------------------------------------------- the clock arithmetic

def test_iso_dates_are_read_leniently():
    assert draft_ops._parse_iso(None) is None and draft_ops._parse_iso("") is None and draft_ops._parse_iso("later") is None
    assert draft_ops._parse_iso("2026-11-01T10:00:00Z") == datetime(2026, 11, 1, 10, tzinfo=timezone.utc)
    assert draft_ops._parse_iso("2026-11-01T10:00:00").tzinfo is not None


def test_the_pick_clock_counts_down_from_the_shorter_of_the_leagues_and_the_personal_limit():
    current = now()
    started = current - timedelta(seconds=20)
    secs = lambda **f: draft_ops._seconds_until_expiry({"status": "active", "current_pick_started_at": iso(started), **f}, current)
    assert secs(time_per_pick=90) == 70
    assert secs(pick_time_seconds=45) == 25
    assert secs() == 40, "a draft without a limit defaults to 60 seconds"
    assert secs(time_per_pick=90, personal_pick_timer_seconds=30) == 10
    assert secs(time_per_pick=30, personal_pick_timer_seconds=300) == 10, "a personal limit can only shorten the clock"
    assert secs(time_per_pick=90, personal_pick_timer_seconds="soon") == 70
    assert secs(time_per_pick=10) < 0, "a late pick shows negative seconds"
    assert draft_ops._seconds_until_expiry({"status": "paused", "current_pick_started_at": iso(started)}, current) is None
    assert draft_ops._seconds_until_expiry({"status": "active"}, current) is None


# ---------------------------------------------------------------- the panel

@pytest.fixture
def room(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    manager, empty_owner, co_owner = security_users(), security_users(), security_users()
    team_a = private_team["id"]
    db.teams.update_one({"_id": ObjectId(team_a)}, {"$set": {"name": "Alpha", "owner_id": manager["id"], "co_owner_ids": [co_owner["id"]]}})
    team_b = str(db.teams.insert_one({"league_id": league_id, "name": "Beta", "owner_id": None, "roster": [], "admin_managed": True}).inserted_id)
    draft_id = str(db.drafts.insert_one({
        "league_id": league_id, "name": "Rookie draft", "status": "active", "current_pick": 2, "snake_draft": False, "team_abbrs": ["AAA", "BBB"],
        "team_map": {"AAA": {"id": team_a, "name": "Alpha"}, "BBB": {"id": team_b, "name": "Beta"}}, "total_rounds": 3,
        "picks": [{"player_id": "p1"}, {"player_id": None}], "current_pick_started_at": iso(now() - timedelta(seconds=10)), "time_per_pick": 60,
        "scheduled_time": iso(now())}).inserted_id)
    ctx = {"db": db, "league_id": league_id, "commissioner": private_team["owner"], "manager": manager, "co_owner": co_owner, "stranger": security_users(),
           "draft_id": draft_id, "team_a": team_a, "team_b": team_b, "empty_owner": empty_owner}
    yield ctx
    for coll in ("drafts", "commissioner_pings", "draft_undo_audit"):
        db[coll].delete_many({"league_id": league_id})
    db.notifications.delete_many({"user_id": {"$in": [manager["id"], co_owner["id"]]}})
    draft_ops._PING_LAST_FIRED.clear()


def test_the_panel_is_for_commissioners_and_shows_the_team_on_the_clock(room):
    path = f"/leagues/{room['league_id']}/draft-ops"
    assert call("GET", path).status_code == 401
    assert call("GET", path, room["manager"]).status_code == 403
    assert call("GET", "/leagues/not-an-id/draft-ops", room["commissioner"]).status_code == 400
    assert call("GET", f"/leagues/{ObjectId()}/draft-ops", room["commissioner"]).status_code == 404
    room["db"].drafts.insert_one({"league_id": room["league_id"], "name": "Old", "status": "archived"})
    room["db"].drafts.insert_one({"league_id": room["league_id"], "status": "scheduled", "scheduled_time": iso(now() + timedelta(days=1))})
    body = call("GET", path, room["commissioner"]).json()
    by_name = {d["name"]: d for d in body["drafts"]}
    assert "Old" not in by_name and "(unnamed draft)" in by_name
    live = by_name["Rookie draft"]
    assert (live["picks_made"], live["total_picks"], live["team_count"], live["current_pick"]) == (1, 6, 2, 2)
    assert live["on_clock"]["abbr"] == "BBB" and live["on_clock"]["team_name"] == "Beta"
    assert live["on_clock"]["admin_managed"] is True and live["on_clock"]["is_ownerless"] is True and live["on_clock"]["owners"] == []
    assert 40 <= live["seconds_remaining"] <= 50 and live["missed_pick_action"] == "auto-select" and live["timer_paused"] is False
    assert set(body["workers"]) == {"autostart", "pick_timer"} and body["workers"]["pick_timer"]["expected_interval_seconds"] == 15

    room["db"].drafts.update_one({"_id": ObjectId(room["draft_id"])}, {"$set": {"current_pick": 1}})
    first = {d["name"]: d for d in call("GET", path, room["commissioner"]).json()["drafts"]}["Rookie draft"]["on_clock"]
    assert first["abbr"] == "AAA" and first["is_ownerless"] is False and first["admin_managed"] is False
    assert {o["id"] for o in first["owners"]} == {room["manager"]["id"], room["co_owner"]["id"]} and all(o["online"] is False for o in first["owners"])


def test_worker_heartbeats_turn_green_only_when_recent_and_error_free(room):
    db = room["db"]
    path = f"/leagues/{room['league_id']}/draft-ops"
    db.draft_autostart_runs.replace_one({"_id": "latest"}, {"_id": "latest", "finished_at": iso(now() - timedelta(seconds=30)), "counts": {"started": 1}, "error": None}, upsert=True)
    db.draft_pick_timer_runs.replace_one({"_id": "latest"}, {"_id": "latest", "finished_at": iso(now() - timedelta(seconds=120)), "counts": {}, "error": None}, upsert=True)
    try:
        workers = call("GET", path, room["commissioner"]).json()["workers"]
        assert workers["autostart"]["healthy"] is True and workers["autostart"]["counts"] == {"started": 1}
        assert workers["pick_timer"]["healthy"] is False, "120s is more than 3 times a 15s cadence"
        db.draft_autostart_runs.update_one({"_id": "latest"}, {"$set": {"error": "boom"}})
        broken = call("GET", path, room["commissioner"]).json()["workers"]["autostart"]
        assert broken["healthy"] is False and broken["error"] == "boom"
    finally:
        db.draft_autostart_runs.delete_one({"_id": "latest"})
        db.draft_pick_timer_runs.delete_one({"_id": "latest"})


# ---------------------------------------------------------------- nudging a manager

def ping(room, who="commissioner", **body):
    body.setdefault("user_id", room["manager"]["id"])
    return call("POST", f"/leagues/{room['league_id']}/drafts/{room['draft_id']}/ping-owner", room[who], json=body)


def test_only_commissioners_can_nudge_and_only_managers_in_that_draft(room):
    assert ping(room, "manager").status_code == 403
    assert call("POST", f"/leagues/not-an-id/drafts/{room['draft_id']}/ping-owner", room["commissioner"], json={"user_id": "x"}).status_code == 400
    assert call("POST", f"/leagues/{ObjectId()}/drafts/{room['draft_id']}/ping-owner", room["commissioner"], json={"user_id": "x"}).status_code == 404
    assert call("POST", f"/leagues/{room['league_id']}/drafts/bad/ping-owner", room["commissioner"], json={"user_id": "x"}).status_code == 400
    assert call("POST", f"/leagues/{room['league_id']}/drafts/{ObjectId()}/ping-owner", room["commissioner"], json={"user_id": "x"}).status_code == 404
    assert ping(room, user_id=room["stranger"]["id"]).status_code == 400, "only a team's owner or co-owner can be pinged"
    room["db"].drafts.update_one({"_id": ObjectId(room["draft_id"])}, {"$set": {"status": "completed"}})
    assert ping(room).status_code == 400
    room["db"].drafts.update_one({"_id": ObjectId(room["draft_id"])}, {"$set": {"status": "active", "league_id": "another"}})
    assert ping(room).status_code == 404, "a draft from another league is not found here"


def test_a_nudge_notifies_the_manager_once_per_five_minutes_and_is_logged(room):
    done = ping(room, message="  Your pick, please  ")
    assert done.status_code == 200, done.text
    body = done.json()
    assert "in_app" in body["channels_fired"] and body["next_ping_at"] and body["cooldown_seconds"] == 300
    note = room["db"].notifications.find_one({"user_id": room["manager"]["id"], "title": {"$regex": "Commissioner ping"}})
    assert note and "Your pick, please" in note["message"]
    again = ping(room)
    assert again.status_code == 429 and "Try again in" in again.text
    other_manager = ping(room, user_id=room["co_owner"]["id"])
    assert other_manager.status_code == 200, "the limit is per manager"
    assert ping(room, message="x" * 201).status_code == 422
    log = list(room["db"].commissioner_pings.find({"league_id": room["league_id"]}))
    assert len(log) == 2 and log[0]["custom_message"] == "Your pick, please"


# ---------------------------------------------------------------- the transparency feeds

def test_league_members_see_commissioner_overrides_newest_first(room):
    db, league_id = room["db"], room["league_id"]
    path = f"/leagues/{league_id}/commissioner-overrides"
    assert call("GET", path, room["stranger"]).status_code == 403
    assert call("GET", "/leagues/not-an-id/commissioner-overrides", room["manager"]).status_code == 400
    assert call("GET", f"/leagues/{ObjectId()}/commissioner-overrides", room["manager"]).status_code == 404
    db.draft_undo_audit.insert_one({"league_id": league_id, "undone_at": iso(now() - timedelta(hours=3)), "commissioner_id": room["commissioner"]["id"], "commissioner_name": "Boss",
                                    "reason": "Misclick", "pick_number": 4, "removed_count": 2, "cascade": True, "removed_picks": [{"player": {"name": "Star"}, "team": "AAA"}],
                                    "on_the_clock_after": "AAA"})
    db.commissioner_pings.insert_one({"league_id": league_id, "draft_id": room["draft_id"], "commissioner_id": room["commissioner"]["id"], "target_user_id": room["manager"]["id"],
                                      "target_team_name": "Alpha", "custom_message": "Hurry", "channels_fired": ["email"], "created_at": iso(now() - timedelta(hours=1))})
    db.commissioner_pings.insert_one({"league_id": league_id, "draft_id": "d", "commissioner_id": "gone", "target_user_id": "gone", "created_at": iso(now() - timedelta(hours=5))})
    body = call("GET", path, room["manager"]).json()
    assert body["count"] == 3
    kinds = [(e["type"], e["detail"].get("target_name") or e["detail"].get("player_name")) for e in body["events"]]
    assert kinds[0][0] == "owner_ping" and kinds[1] == ("pick_undo", "Star") and kinds[2] == ("owner_ping", "Manager")
    assert body["events"][0]["commissioner"]["name"] == room["commissioner"]["username"] and body["events"][2]["commissioner"]["name"] == "Commissioner"
    assert body["events"][1]["detail"]["cascade"] is True and body["events"][1]["reason"] == "Misclick"
    assert call("GET", path, room["commissioner"], params={"limit": 1}).json()["count"] == 1
    assert call("GET", path, room["commissioner"], params={"limit": 0}).json()["count"] == 1, "the limit is held between 1 and 100"


def test_platform_admins_see_every_leagues_overrides_with_totals_and_a_daily_trend(room):
    db, league_id = room["db"], room["league_id"]
    path = "/admin/commissioner-activity"
    assert call("GET", path, room["commissioner"]).status_code == 403
    db.users.update_one({"_id": ObjectId(room["stranger"]["id"])}, {"$set": {"role": "admin"}})
    db.draft_undo_audit.insert_one({"league_id": league_id, "undone_at": iso(now() - timedelta(days=1)), "commissioner_id": room["commissioner"]["id"], "commissioner_name": "Boss"})
    db.commissioner_pings.insert_one({"league_id": league_id, "draft_id": "d", "commissioner_id": room["commissioner"]["id"], "target_user_id": "t", "created_at": iso(now() - timedelta(days=2))})
    db.commissioner_pings.insert_one({"league_id": "x" * 24, "draft_id": "d", "commissioner_id": "nobody", "target_user_id": "t", "created_at": iso(now() - timedelta(days=60))})
    try:
        feed = call("GET", path, room["stranger"], params={"days": 30}).json()
        mine = [e for e in feed["events"] if e["league_id"] == league_id]
        assert {e["type"] for e in mine} == {"pick_undo", "owner_ping"} and all(e["league_name"] for e in mine)
        assert all(e["at"] > iso(now() - timedelta(days=31)) for e in feed["events"]), "older events fall outside the window"
        assert feed["window_days"] == 30 and len(feed["trend"]) == 30 and feed["aggregates"]["source"] in ("rollup", "live_scan_fallback")
        assert feed["aggregates"]["totals"]["total"] >= 2
        assert call("GET", path, room["stranger"], params={"days": 9999, "limit": 9999}).json()["window_days"] == 365

        day = (now() - timedelta(days=1)).date().isoformat()
        db.commissioner_activity_daily.insert_many([
            {"day": day, "kind": "league", "id": league_id, "name": "Rolled up league", "undos": 4, "pings": 1},
            {"day": day, "kind": "commissioner", "id": room["commissioner"]["id"], "name": "Boss", "undos": 4, "pings": 1},
        ])
        rolled = call("GET", path, room["stranger"]).json()
        assert rolled["aggregates"]["source"] == "rollup"
        assert {"id": league_id, "name": "Rolled up league", "undos": 4, "pings": 1, "total": 5} in rolled["aggregates"]["by_league"]
        assert {"day": day, "undos": 4, "pings": 1, "total": 5}.items() <= next(d for d in rolled["trend"] if d["day"] == day).items()
    finally:
        db.commissioner_activity_daily.delete_many({"id": {"$in": [league_id, room["commissioner"]["id"]]}})
        db.draft_undo_audit.delete_many({"league_id": league_id})
        db.commissioner_pings.delete_many({"commissioner_id": {"$in": ["nobody", room["commissioner"]["id"]]}})
