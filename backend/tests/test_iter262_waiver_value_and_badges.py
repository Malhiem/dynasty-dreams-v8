"""Waiver value (net of the dropped player, capped), percentiles, badges and cache-backed endpoints."""
from datetime import date, datetime, timedelta, timezone

import pytest

from routes import manager_skill as skill_routes, ratings as ratings_routes
from router_test_utils import isolated_router_app
from services import manager_skill as ms
from services.waiver_value import ADD_CAP, add_value, pair_drop, team_waiver_value

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
GAME = (T0 + timedelta(days=5)).isoformat()


def test_add_value_is_net_and_capped():
    assert add_value(40, 15) == 25 and add_value(5, 30) == -25 and add_value(500, 0) == ADD_CAP and add_value(0, 900) == -ADD_CAP


def test_pair_drop_picks_the_nearest_non_trade_release():
    add = {"player_id": "x", "acquired_at": T0}
    rel = lambda pid, secs, src="waiver": {"player_id": pid, "released_at": T0 + timedelta(seconds=secs), "release_source": src}
    assert pair_drop(add, [rel("a", 90), rel("b", 10), rel("c", 5, "trade")])["player_id"] == "b"
    assert pair_drop(add, [rel("a", 600), rel("x", 1)]) is None             # too far apart, or the added player himself


def test_percentiles_badges_and_ties():
    pool = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert ms.percentile_of(10, pool) == 95.0 and ms.percentile_of(1, pool) == 5.0 and ms.percentile_of(5, []) is None
    assert ms.percentile_of(5, [5, 5, 5, 5]) == 50.0                                 # all ties -> the middle
    assert ms.badge_for("lineup", 99.5)["level"] == "Top 1%" and ms.badge_for("waiver", 92)["level"] == "Top 10%"
    assert ms.badge_for("lineup", 60) is None and ms.badge_for("lineup", None) is None


async def seed_swap(db, drop_goals, add_goals, active=True):
    lid = (await db.leagues.insert_one({"name": "L", "season_start_date": "2026-01-01"})).inserted_id
    team = str((await db.teams.insert_one({"league_id": str(lid), "name": "T", "owner_id": "o"})).inserted_id)
    mk = lambda n, g: db.players.insert_one({"name": n, "position": "C", "live_stats": {n: {"goals": g, "updated_at": GAME}}})
    add_id, drop_id = str((await mk("1", add_goals)).inserted_id), str((await mk("2", drop_goals)).inserted_id)
    base = {"team_id": team, "league_id": str(lid)}
    await db.player_ownership_periods.insert_many([
        {**base, "player_id": drop_id, "acquired_at": T0 - timedelta(days=30), "released_at": T0 + timedelta(seconds=5),
         "source": "draft", "release_source": "waiver"},
        {**base, "player_id": add_id, "acquired_at": T0, "released_at": None, "source": "waiver"}])
    if not active:
        await db.lineup_status_periods.insert_one({**base, "player_id": add_id, "position": "bench", "started_at": T0, "ended_at": None})
    return await db.leagues.find_one({"_id": lid}), team


@pytest.mark.asyncio
async def test_a_better_pickup_than_the_drop_is_positive_and_a_benched_add_is_not():
    async with isolated_router_app(skill_routes) as ctx:
        good = await team_waiver_value(ctx.db, *(await seed_swap(ctx.db, 1, 3)), date(2026, 1, 1), date(2026, 2, 1))
        bad = await team_waiver_value(ctx.db, *(await seed_swap(ctx.db, 3, 1)), date(2026, 1, 1), date(2026, 2, 1))
        benched = await team_waiver_value(ctx.db, *(await seed_swap(ctx.db, 1, 3, active=False)), date(2026, 1, 1), date(2026, 2, 1))
        assert good["adds"] == 1 and good["value"] > 0 and good["best"][0]["dropped"] == "2"
        assert bad["value"] < 0 and bad["worst"]
        assert benched["value"] < 0          # produced nothing for the team, and gave up the dropped player's points


@pytest.mark.asyncio
async def test_endpoint_percentiles_come_from_qualifying_teams_only():
    async with isolated_router_app(skill_routes) as ctx:
        ratings_routes.setup(dict(skill_routes._deps))
        db = ctx.db
        ms._pools["at"] = None
        for i in range(20):                                         # 20 qualifying teams, efficiency .50 .. .88
            await db.manager_skill.insert_one({"_id": f"t{i}", "qualifying": True,
                "lineup": {"efficiency": 0.5 + i / 50, "actual": 50 + i, "optimal": 100, "days_scored": 30},
                "waiver": {"adds": 5, "value": float(i)}, "computed_at": datetime.now(timezone.utc)})
        await db.manager_skill.insert_one({"_id": "small", "qualifying": False,      # a 3-team league: left out of the pool
            "lineup": {"efficiency": 0.99, "actual": 99, "optimal": 100, "days_scored": 30}, "waiver": {"adds": 5, "value": 99.0},
            "computed_at": datetime.now(timezone.utc)})
        lid = str((await db.leagues.insert_one({"name": "L"})).inserted_id)
        tid = (await db.teams.insert_one({"league_id": lid, "name": "Star", "owner_id": "u1"})).inserted_id
        await db.manager_skill.insert_one({"_id": str(tid), "qualifying": True, "league_id": lid,
            "lineup": {"efficiency": 0.95, "actual": 95, "optimal": 100, "days_scored": 30, "start": "", "end": ""},
            "waiver": {"adds": 4, "value": 50.0, "best": [], "worst": []}, "computed_at": datetime.now(timezone.utc)})
        body = (await ctx.client.get(f"/api/teams/{tid}/manager-skill")).json()
        assert body["lineup_percentile"] > 95 and body["waiver_percentile"] > 95
        assert {b["key"] for b in body["badges"]} == {"lineup", "waiver"}
        thin = (await db.teams.insert_one({"league_id": lid, "name": "Thin", "owner_id": "u2"})).inserted_id
        await db.manager_skill.insert_one({"_id": str(thin), "qualifying": True, "league_id": lid,
            "lineup": {"efficiency": 1.0, "actual": 5, "optimal": 5, "days_scored": 2}, "waiver": {"adds": 1, "value": 90.0},
            "computed_at": datetime.now(timezone.utc)})
        body = (await ctx.client.get(f"/api/teams/{thin}/manager-skill")).json()
        assert body["lineup_provisional"] and body["waiver_provisional"] and body["badges"] == []
