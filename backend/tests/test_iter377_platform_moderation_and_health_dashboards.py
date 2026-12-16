"""The platform admin's moderator notes, league-health report, sync status, support metrics, uptime counters and server-log tail."""
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException

from routes import platform_ops
from test_iter376_platform_analytics_and_hockey_insights import at, world  # noqa: F401


class Body:
    def __init__(self, payload):
        self.payload = payload

    async def json(self):
        return self.payload


def test_moderator_notes_are_added_listed_newest_first_and_deleted_only_for_their_own_user(world):
    db, run = world["db"], world["run"]
    first = run(platform_ops.add_mod_note("user-1", Body({"body": "  First warning  ", "category": "warning"})))
    second = run(platform_ops.add_mod_note("user-1", Body({"body": "Helpful in chat"})))
    run(platform_ops.add_mod_note("user-2", Body({"body": "Someone else", "category": "positive"})))
    assert first["ok"] and second["note_id"] != first["note_id"]
    notes = run(platform_ops.list_mod_notes("user-1", None))["notes"]
    assert [(n["body"], n["category"], n["author_email"]) for n in notes] == [("Helpful in chat", "general", "admin@x.test"), ("First warning", "warning", "admin@x.test")]
    assert run(db.user_mod_notes.find_one({"user_id": "user-1", "body": "First warning"}))["author_id"] == "admin-1"
    for payload, status in (({"body": "   "}, 400), ({}, 400), ({"body": "x", "category": "rant"}, 400)):
        with pytest.raises(HTTPException) as refused:
            run(platform_ops.add_mod_note("user-1", Body(payload)))
        assert refused.value.status_code == status
    long = run(platform_ops.add_mod_note("user-3", Body({"body": "y" * 2500})))
    assert len(run(db.user_mod_notes.find_one({"_id": ObjectId(long["note_id"])}))["body"]) == 2000, "notes are cut at 2,000 characters"
    for note_user, note_id, status in (("user-2", first["note_id"], 404), ("user-1", "garbage", 400), ("user-1", str(ObjectId()), 404)):
        with pytest.raises(HTTPException) as refused:
            run(platform_ops.delete_mod_note(note_user, note_id, None))
        assert refused.value.status_code == status
    assert run(platform_ops.delete_mod_note("user-1", first["note_id"], None)) == {"ok": True}
    assert [n["body"] for n in run(platform_ops.list_mod_notes("user-1", None))["notes"]] == ["Helpful in chat"]


def test_league_health_lists_idle_commissioners_orphaned_teams_dead_leagues_and_short_leagues(world):
    db, run = world["db"], world["run"]
    idle = run(db.users.insert_one({"email": "idle@x.test"})).inserted_id
    active = run(db.users.insert_one({"email": "active@x.test"})).inserted_id
    run(db.user_login_audit.insert_many([{"user_id": str(idle), "ts": at(60)}, {"user_id": str(active), "ts": at(1)}]))
    problem = str(run(db.leagues.insert_one({"name": "Problem League", "commissioner_id": str(idle), "status": "active", "max_teams": 4})).inserted_id)
    run(db.teams.insert_many([{"league_id": problem, "owner_id": "o1"}, {"league_id": problem}]))
    run(db.matchups.insert_one({"league_id": problem, "created_at": datetime.now(timezone.utc) - timedelta(days=90)}))
    fine = str(run(db.leagues.insert_one({"name": "Fine League", "commissioner_id": str(active), "status": "active", "num_teams": 1})).inserted_id)
    run(db.teams.insert_one({"league_id": fine, "owner_id": "o2"}))
    run(db.matchups.insert_one({"league_id": fine, "created_at": datetime.now(timezone.utc)}))
    string_dead = str(run(db.leagues.insert_one({"name": "Stringly Dead", "commissioner_id": "not-an-object-id", "status": "active"})).inserted_id)
    run(db.matchups.insert_one({"league_id": string_dead, "created_at": at(90)}))
    never_logged_in = run(db.users.insert_one({"email": "never@x.test"})).inserted_id
    run(db.leagues.insert_one({"name": "Silent Commish", "commissioner_id": str(never_logged_in), "status": "archived"}))

    body = run(platform_ops.league_health(None, days_inactive=30))
    assert body["total_leagues"] == 4 and body["days_inactive"] == 30
    assert sorted((c["league_name"], c["commissioner_email"], bool(c["last_login"])) for c in body["inactive_commissioners"]) == [("Problem League", "idle@x.test", True), ("Silent Commish", "never@x.test", False)]
    assert body["orphaned_teams"] == [{"league_id": problem, "league_name": "Problem League", "orphaned_team_count": 1, "total_teams": 2}]
    assert body["capacity_issues"] == [{"league_id": problem, "league_name": "Problem League", "current_teams": 2, "expected_teams": 4}]
    assert sorted(d["league_name"] for d in body["dead_leagues"]) == ["Problem League", "Stringly Dead"]
    assert run(platform_ops.league_health(None, days_inactive=365))["dead_leagues"] == []


def test_sync_status_reports_player_counts_staleness_and_recent_errors(world):
    db, run = world["db"], world["run"]
    empty = run(platform_ops.sync_status(None))
    assert empty["healthy"] is False and empty["players_total"] == 0 and empty["last_sync_at"] is None and empty["recent_errors"] == []
    run(db.players.insert_many([{"name": "Fresh", "nhl_id": 1, "last_synced_at": at(0)}, {"name": "Stale", "nhl_id": 2, "last_synced_at": at(3)}, {"name": "Never", "nhl_id": None}]))
    run(db.sync_events.insert_many([{"level": "error", "ts": at(1), "source": "nhl", "message": "boom"}, {"level": "info", "ts": at(0), "message": "fine"}, {"level": "error", "ts": at(2), "source": "roster", "message": "older"}]))
    body = run(platform_ops.sync_status(None))
    assert (body["healthy"], body["players_total"], body["players_with_nhl_id"], body["players_stale_24h"]) == (True, 3, 2, 2)
    assert body["last_sync_at"] == at(0) and isinstance(body["career_cache_size"], int)
    assert [(e["source"], e["message"]) for e in body["recent_errors"]] == [("nhl", "boom"), ("roster", "older")]


def test_support_metrics_count_reports_by_status_and_category_and_average_the_response_time(world):
    db, run = world["db"], world["run"]
    created = datetime.now(timezone.utc) - timedelta(days=3)
    run(db.user_reports.insert_many([
        {"status": "open", "category": "spam", "created_at": created.isoformat()},
        {"status": "resolved", "category": "spam", "created_at": created.isoformat(), "resolved_at": (created + timedelta(hours=4)).isoformat()},
        {"status": "resolved", "category": "abuse", "created_at": created.isoformat().replace("+00:00", "Z"), "resolved_at": (created + timedelta(hours=2)).isoformat().replace("+00:00", "Z")},
        {"status": "dismissed", "created_at": created.isoformat(), "resolved_at": "not a time"},
        {"created_at": created.isoformat()},
        {"status": "open", "category": "old", "created_at": at(100)},
    ]))
    body = run(platform_ops.support_metrics(None, days=30))
    assert (body["total_reports"], body["open"], body["resolved"], body["dismissed"], body["avg_response_hours"]) == (5, 2, 2, 1, 3.0)
    assert body["by_category"][0] == {"category": "spam", "count": 2} and {"category": "other", "count": 2} in body["by_category"]
    none_resolved = run(platform_ops.support_metrics(None, days=1))
    assert none_resolved["total_reports"] == 0 and none_resolved["avg_response_hours"] is None


def test_uptime_counts_recent_waiver_runs_trades_and_logins_and_reads_the_backend_log_time(world):
    db, run, logs = world["db"], world["run"], world["logs"]
    assert run(platform_ops.uptime(None))["backend_log_mtime"] is None
    run(db.waiver_runs.insert_many([{"ts": at(0)}, {"ts": at(5)}]))
    run(db.trades.insert_many([{"created_at": at(0)}, {"created_at": at(0)}, {"created_at": at(9)}]))
    run(db.user_login_audit.insert_one({"ts": at(0)}))
    (logs / "backend.err.log").write_text("started")
    body = run(platform_ops.uptime(None))
    assert (body["waivers_24h"], body["trades_24h"], body["logins_24h"]) == (1, 2, 1) and body["backend_log_mtime"].startswith(str(datetime.now(timezone.utc).year))


def test_server_logs_return_the_tail_of_the_chosen_service_with_errors_marked(world):
    run, logs = world["run"], world["logs"]
    (logs / "frontend.out.log").write_text("\n".join(["compiled", "Traceback: oops", "ready"]))
    body = run(platform_ops.server_logs(None, service="frontend", lines=2))
    assert body["service"] == "frontend" and [(r["line"], r["is_error"]) for r in body["lines"]] == [("Traceback: oops", True), ("ready", False)] and body["error_count"] == 1
    assert run(platform_ops.server_logs(None, service="backend", lines=100))["log_file"] is None
