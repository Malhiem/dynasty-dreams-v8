"""Lineup efficiency: best-lineup math, benching costs points, and the endpoints follow the ELO privacy rules."""
from datetime import datetime, timezone

import pytest
from bson import ObjectId

from routes import manager_skill as skill_routes, ratings as ratings_routes
from router_test_utils import isolated_router_app
from services.lineup_efficiency import best_lineup_points, team_lineup_efficiency

NOW = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)
ACQ = datetime(2025, 12, 1, tzinfo=timezone.utc)


def rows(*pairs):
    return [{"position": pos, "fpts": f} for pos, f in pairs]


def test_best_lineup_fills_slots_by_position():
    # 3 C: two take C slots, the third (lowest-but-one) goes to UTIL; a 4th C is out. Goalies: top 2 of 3.
    day = rows(("C", 10), ("C", 9), ("C", 8), ("C", 1), ("G", 7), ("G", 5), ("G", 4))
    assert best_lineup_points(day) == 10 + 9 + 8 + 7 + 5          # UTIL takes the third C
    # wingers: LW slot, RW slot, then W flex takes the best remaining winger, UTIL the best of what is left
    wings = rows(("LW", 6), ("LW", 5), ("LW", 4), ("RW", 3), ("D", 2))
    assert best_lineup_points(wings) == 6 + 3 + 5 + 2 + 4          # LW 6, RW 3, W 5, D 2, UTIL 4
    assert best_lineup_points([]) == 0
    assert best_lineup_points(rows(("G", 3), ("G", 2), ("G", 1)), goalie_slots=1) == 3


async def seed(db, benched):
    lid = (await db.leagues.insert_one({"name": "L", "season_start_date": "2026-01-01"})).inserted_id
    team = str((await db.teams.insert_one({"league_id": str(lid), "name": "T", "owner_id": "o"})).inserted_id)
    league = await db.leagues.find_one({"_id": lid})
    star = (await db.players.insert_one({"name": "Star", "position": "C", "live_stats": {"1": {"goals": 2, "updated_at": NOW.isoformat()}}})).inserted_id
    dud = (await db.players.insert_one({"name": "Dud", "position": "C", "live_stats": {"2": {"goals": 0, "updated_at": NOW.isoformat()}}})).inserted_id
    for pid in (star, dud):
        await db.player_ownership_periods.insert_one({"player_id": str(pid), "team_id": team, "league_id": str(lid), "acquired_at": ACQ, "released_at": None})
    await db.lineup_status_periods.insert_one({"player_id": str(star), "team_id": team, "league_id": str(lid),
                                               "position": "bench" if benched else "forward", "started_at": ACQ, "ended_at": None})
    return league, team


@pytest.mark.asyncio
async def test_benching_a_scorer_costs_efficiency():
    async with isolated_router_app(skill_routes) as ctx:
        from datetime import date
        full = await team_lineup_efficiency(ctx.db, *(await seed(ctx.db, False)), date(2026, 1, 1), date(2026, 1, 31))
        cost = await team_lineup_efficiency(ctx.db, *(await seed(ctx.db, True)), date(2026, 1, 1), date(2026, 1, 31))
        assert full["efficiency"] == 1.0 and full["left_on_bench"] == 0
        assert cost["efficiency"] == 0.0 and cost["left_on_bench"] > 0 and cost["optimal"] == full["optimal"]
        assert full["days_scored"] == 1


@pytest.mark.asyncio
async def test_endpoints_follow_the_elo_privacy_rules():
    async with isolated_router_app(skill_routes) as ctx:
        ratings_routes.setup(dict(skill_routes._deps))      # the real server gives both routers the same deps
        db = ctx.db
        uid = str((await db.users.insert_one({"name": "U", "username": "u261", "email": "u261@e.com"})).inserted_id)
        ids = {}
        for name, flags in (("public", {}), ("private", {"is_private": True}), ("out", {"elo_enabled": False})):
            lid = str((await db.leagues.insert_one({"name": name, **flags})).inserted_id)
            ids[name] = str((await db.teams.insert_one({"league_id": lid, "name": f"T {name}", "owner_id": uid})).inserted_id)
        assert (await ctx.client.get(f"/api/teams/{ids['public']}/lineup-efficiency")).status_code == 200
        assert (await ctx.client.get(f"/api/teams/{ids['private']}/lineup-efficiency")).status_code == 404   # outsider
        assert (await ctx.client.get(f"/api/teams/{ids['out']}/lineup-efficiency")).status_code == 404
        body = (await ctx.client.get("/api/u/u261/manager-skill")).json()
        assert [t["team_name"] for t in body["teams"]] == ["T public"] and body["provisional"] is True
