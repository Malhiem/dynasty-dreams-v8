"""The platform admin's analytics (engagement, league survival, revenue, feature usage) and hockey insights (goalie streaming, category balance, IR stashing), computed on a clean database."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from routes import platform_ops

NOW = datetime.now(timezone.utc)


def at(days_ago=0, **extra):
    return (NOW - timedelta(days=days_ago, **extra)).isoformat()


@pytest.fixture()
def world(monkeypatch, tmp_path):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"insights_{uuid.uuid4().hex[:10]}"]
    state = {"user": {"_id": "admin-1", "role": "admin", "email": "admin@x.test"}}

    async def current_user(request):
        return state["user"]

    monkeypatch.setattr(platform_ops, "_deps", {"db": db, "get_current_user": current_user})
    monkeypatch.setattr(platform_ops, "_LOG_DIR", tmp_path)
    try:
        yield {"db": db, "state": state, "logs": tmp_path, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def test_engagement_reports_daily_and_monthly_active_users_and_how_many_of_each_signup_month_stayed(world):
    db, run = world["db"], world["run"]
    users = [run(db.users.insert_one({"created_at": created})).inserted_id for created in ("2026-09-03T10:00:00", datetime(2026, 9, 20), datetime(2026, 10, 1), None, datetime(2026, 11, 1))]
    uid = [str(u) for u in users]
    run(db.user_login_audit.insert_many([
        {"user_id": uid[0], "ts": at(0)}, {"user_id": uid[0], "ts": at(0, hours=1)}, {"user_id": uid[1], "ts": at(0)},
        {"user_id": uid[2], "ts": at(2)}, {"user_id": uid[3], "ts": at(3)}, {"user_id": "gone", "ts": at(100)},
    ]))
    body = run(platform_ops.analytics_engagement(None, days=30))
    assert [d["dau"] for d in body["dau_series"]] == [1, 1, 2] and body["dau_series"][-1]["day"] == at(0)[:10]
    assert (body["mau"], body["latest_dau"], body["dau_mau_ratio"]) == (4, 2, 0.5)
    cohorts = {c["cohort"]: c for c in body["cohort_retention"]}
    assert cohorts["2026-09"] == {"cohort": "2026-09", "total": 2, "retained": 2, "retention_pct": 100.0}
    assert cohorts["2026-10"]["retained"] == 1 and cohorts["2026-11"] == {"cohort": "2026-11", "total": 1, "retained": 0, "retention_pct": 0.0}
    assert len(cohorts) == 3, "a user with no signup date is in no cohort"
    assert run(platform_ops.analytics_engagement(None, days=7))["mau"] == 4, "the month-active count does not depend on the chart window"
    run(db.user_login_audit.delete_many({}))
    quiet = run(platform_ops.analytics_engagement(None, days=7))
    assert (quiet["mau"], quiet["latest_dau"], quiet["dau_mau_ratio"], quiet["dau_series"]) == (0, 0, 0, [])


def test_league_survival_shows_what_share_of_each_years_leagues_is_still_active(world):
    db, run = world["db"], world["run"]
    run(db.leagues.insert_many([{"created_at": "2025-02-01", "status": "active"}, {"created_at": "2025-06-01", "status": "archived"}, {"created_at": datetime(2026, 1, 1), "status": "active"},
                                {"status": "active"}]))
    assert run(platform_ops.analytics_league_survival(None)) == {"by_year": [{"year": "2025", "total": 2, "still_active": 1, "survival_pct": 50.0}, {"year": "2026", "total": 1, "still_active": 1, "survival_pct": 100.0}]}


def test_revenue_counts_only_paid_transactions_by_month_and_lists_the_latest(world):
    db, run = world["db"], world["run"]
    run(db.payment_transactions.insert_many([
        {"session_id": "s1", "amount": 500, "currency": "usd", "payment_status": "paid", "created_at": "2026-10-05T00:00:00+00:00", "user_email": "a@x.test"},
        {"session_id": "s2", "amount": 700, "payment_status": "succeeded", "created_at": datetime.now(timezone.utc) - timedelta(days=40)},
        {"session_id": "s3", "amount": 900, "payment_status": "paid", "created_at": datetime.now(timezone.utc) - timedelta(days=2)},
        {"session_id": "s4", "amount": 9999, "payment_status": "pending", "created_at": at(1)},
        {"session_id": "s5", "amount": 1, "payment_status": "paid"},
    ]))
    body = run(platform_ops.analytics_revenue(None, months=12))
    assert body["total_paid_txns"] == 3 and body["total_revenue_cents"] == 2100 and body["months"] == 12
    assert [m["month"] for m in body["by_month"]] == sorted(m["month"] for m in body["by_month"])
    assert body["mrr_cents"] == body["by_month"][-1]["revenue_cents"] and sum(m["txn_count"] for m in body["by_month"]) == 3
    assert [r["session_id"] for r in body["recent_paid_transactions"]] == ["s3", "s2", "s1"] and body["recent_paid_transactions"][2]["user_email"] == "a@x.test"
    assert run(platform_ops.analytics_revenue(None, months=1))["total_paid_txns"] == 1, "a one-month window leaves out older payments"


def test_feature_usage_ranks_api_routes_by_hits_in_the_backend_log(world):
    run, logs = world["run"], world["logs"]
    lines = ['INFO "GET /api/players?x=1 HTTP/1.1" 200'] * 3 + ['INFO "POST /api/trades HTTP/1.1" 200', 'INFO "GET /health HTTP/1.1" 200', "not a request"]
    (logs / "backend.out.log").write_text("\n".join(lines))
    assert run(platform_ops.analytics_feature_usage(None, days=30)) == {"top_endpoints": [{"endpoint": "/api/players", "hits": 3}, {"endpoint": "/api/trades", "hits": 1}], "log_tail_size": 6}


def test_goalie_streaming_flags_teams_that_started_three_or_more_different_goalies(world):
    db, run = world["db"], world["run"]
    def lineup(*goalies):
        return {g: {"slot": "G"} for g in goalies} | {"skater": {"slot": "C"}, "blank": None}
    run(db.activity_feed.insert_many([
        {"event_type": "lineup_set", "team_id": "busy", "ts": at(1), "lineup": lineup("g1", "g2")}, {"event_type": "lineup_set", "team_id": "busy", "ts": at(2), "lineup": lineup("g3")},
        {"event_type": "lineup_set", "team_id": "calm", "ts": at(1), "lineup": lineup("g1", "g2")}, {"event_type": "lineup_set", "ts": at(1), "lineup": lineup("a", "b", "c")},
        {"event_type": "lineup_set", "team_id": "old", "ts": at(20), "lineup": lineup("a", "b", "c")}, {"event_type": "lineup_set", "team_id": "quiet", "ts": at(1)},
    ]))
    body = run(platform_ops.hockey_goalie_streaming(None, days=7))
    assert [(t["team_id"], t["distinct_goalies_started"]) for t in body["flagged_teams"]] == [("busy", 3)] and sorted(body["flagged_teams"][0]["goalie_ids"]) == ["g1", "g2", "g3"]
    assert sorted(t["team_id"] for t in run(platform_ops.hockey_goalie_streaming(None, days=30))["flagged_teams"]) == ["busy", "old"], "a longer window also reaches the older lineup changes"


def test_category_balance_is_open_to_the_leagues_commissioner_and_flags_lopsided_categories(world):
    db, run, state = world["db"], world["run"], world["state"]
    commissioner = ObjectId()
    league = str(run(db.leagues.insert_one({"commissioner_id": str(commissioner)})).inserted_id)
    rich = str(run(db.players.insert_one({"goals": 90, "assists": 30})).inserted_id)
    poor = str(run(db.players.insert_one({"goals": 10, "assists": 30})).inserted_id)
    run(db.teams.insert_many([{"league_id": league, "roster": [rich, "not-an-id"]}, {"league_id": league, "roster": [poor]}, {"league_id": league, "roster": []}, {"league_id": league, "roster": ["bad"]}]))
    state["user"] = {"_id": str(commissioner), "role": "user"}
    body = run(platform_ops.hockey_category_balance(None, league_id=league))
    goals, assists, wins = (next(c for c in body["categories"] if c["category"] == k) for k in ("goals", "assists", "wins"))
    assert goals == {"category": "goals", "mean": 50.0, "cov": 0.8, "flagged": True}
    assert assists["cov"] == 0.0 and assists["flagged"] is False and wins == {"category": "wins", "mean": 0.0, "cov": 0.0, "flagged": False}
    assert body["categories"][0]["category"] == "goals", "most lopsided first"
    state["user"] = {"_id": "someone-else", "role": "user"}
    with pytest.raises(HTTPException) as refused:
        run(platform_ops.hockey_category_balance(None, league_id=league))
    assert refused.value.status_code == 403
    with pytest.raises(HTTPException) as bad:
        run(platform_ops.hockey_category_balance(None, league_id="not-an-id"))
    assert bad.value.status_code == 403
    state["user"] = {"_id": "admin-1", "role": "admin"}
    unknown = str(ObjectId())
    assert run(platform_ops.hockey_category_balance(None, league_id=unknown)) == {"league_id": unknown, "categories": []}, "a league with no teams has nothing to balance"
    assert run(platform_ops.hockey_category_balance(None, league_id=league))["categories"][0]["category"] == "goals", "platform admins may read any league"


def test_admin_only_endpoints_refuse_everyone_else(world):
    world["state"]["user"] = {"_id": "u1", "role": "user"}
    for call in (platform_ops.analytics_engagement(None, days=30), platform_ops.analytics_league_survival(None), platform_ops.analytics_revenue(None, months=1),
                 platform_ops.analytics_feature_usage(None, days=1), platform_ops.hockey_goalie_streaming(None, days=1), platform_ops.hockey_ir_abuse(None)):
        with pytest.raises(HTTPException) as refused:
            world["run"](call)
        assert refused.value.status_code == 403


def test_ir_slot_stashing_flags_healthy_players_parked_on_ir_once_per_team(world):
    db, run = world["db"], world["run"]
    healthy = str(run(db.players.insert_one({"name": "Healthy Stash", "team": "EDM"})).inserted_id)
    hurt = str(run(db.players.insert_one({"name": "Truly Hurt", "injury_status": "IR"})).inserted_id)
    day_to_day = str(run(db.players.insert_one({"name": "Maybe", "status": "Day-to-Day"})).inserted_id)
    labelled = str(run(db.players.insert_one({"name": "Odd Label", "injury_status": "suspended"})).inserted_id)
    run(db.activity_feed.insert_many([
        {"event_type": "lineup_set", "team_id": "t1", "ts": at(1), "lineup": {healthy: {"section": "ir"}, hurt: {"section": "ir"}, day_to_day: {"section": "ir"}, labelled: {"section": "ir"},
                                                                          "bench-guy": {"section": "bench"}, "not-an-id": {"section": "ir"}, str(ObjectId()): {"section": "ir"}}},
        {"event_type": "lineup_set", "team_id": "t1", "ts": at(2), "lineup": {healthy: {"section": "ir"}}},
        {"event_type": "lineup_set", "team_id": "t2", "ts": at(3), "lineup": {healthy: {"section": "ir"}}},
        {"event_type": "lineup_set", "team_id": "t3", "ts": at(30), "lineup": {healthy: {"section": "ir"}}},
    ]))
    body = run(platform_ops.hockey_ir_abuse(None))
    assert body["flagged_count"] == 3
    assert sorted((f["team_id"], f["player_name"], f["current_status"]) for f in body["flagged"]) == sorted([("t1", "Healthy Stash", "healthy"), ("t1", "Odd Label", "suspended"), ("t2", "Healthy Stash", "healthy")])
    assert next(f for f in body["flagged"] if f["team_id"] == "t2")["nhl_team"] == "EDM"
