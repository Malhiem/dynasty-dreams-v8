"""Draft value (vs the slot equivalent) and trade value (realised production incl. picks, pending until futures resolve)."""
from datetime import datetime, timedelta, timezone

import pytest

from routes import manager_skill as skill_routes
from router_test_utils import isolated_router_app
from services import draft_value, trade_value
from services.manager_skill import MIN_TRADES_FOR_TRADE  # noqa: F401  (the minimum sample is part of the contract)

NOW = datetime.now(timezone.utc)
DAY = timedelta(days=1)


def test_pure_values_are_net_and_capped():
    assert draft_value.slot_values([3, 9, 1]) == [9, 3, 1]
    assert draft_value.pick_value(40, 10) == 30 and draft_value.pick_value(0, 900) == -draft_value.PICK_CAP
    assert trade_value.trade_value(80, 20) == 60 and trade_value.trade_value(0, 999) == -trade_value.TRADE_CAP
    assert trade_value.horizon_days(True) == 4 * 365 and trade_value.horizon_days(False) == 365       # hockey
    assert trade_value.horizon_days(True, "nfl") == trade_value.DEFAULT_HORIZONS[0] < trade_value.horizon_days(True, "nhl")


async def player(db, name, goals, at, ptype="skater", pos="C"):
    return str((await db.players.insert_one({"name": name, "position": pos, "player_type": ptype,
                                             "live_stats": {name: {"goals": goals, "updated_at": at.isoformat()}}})).inserted_id)


@pytest.mark.asyncio
async def test_draft_value_is_zero_sum_against_the_slot_and_pending_until_the_window_passes():
    async with isolated_router_app(skill_routes) as ctx:
        db = ctx.db
        for age, expect_resolved in ((1500, True), (10, False)):
            lid = str((await db.leagues.insert_one({"name": f"L{age}"})).inserted_id)
            at = NOW - age * DAY
            picks = []
            for overall, (team, name, goals) in enumerate([("T1", "B", 1), ("T2", "A", 5), ("T1", "D", 0), ("T2", "C", 3)], start=1):
                pid = await player(db, f"{name}{age}", goals, at + 20 * DAY if expect_resolved else at + DAY)
                picks.append({"overall": overall, "team_id": team, "player_id": pid, "player": {"name": name},
                              "timestamp": at.isoformat()})
            await db.drafts.insert_one({"league_id": lid, "status": "completed", "picks": picks})
            out = await draft_value.league_draft_values(db, await db.leagues.find_one({"name": f"L{age}"}))
            if expect_resolved:
                assert out["T1"]["value"] < 0 < out["T2"]["value"] and round(out["T1"]["value"] + out["T2"]["value"], 6) == 0
                assert out["T2"]["picks"] == 2 and out["T2"]["best"][0]["name"] in ("A", "C")
            else:
                assert out["T1"]["picks"] == 0 and out["T1"]["pending"] == 2


async def seed_futures_trade(db, pick_state):
    """B (rebuilder) trades star S to A for a pick; the pick becomes prospect X (used by B) or is still unspent / used by someone else."""
    lid = str((await db.leagues.insert_one({"name": f"F-{pick_state}"})).inserted_id)
    t0 = NOW - 1500 * DAY
    star = await player(db, f"S-{pick_state}", 4, t0 + 50 * DAY)
    star_late = await db.players.update_one({"name": f"S-{pick_state}"}, {"$set": {"live_stats.late": {"goals": 4, "updated_at": (t0 + 300 * DAY).isoformat()}}})
    prospect = await player(db, f"X-{pick_state}", 1, t0 + 200 * DAY, ptype="prospect")
    await db.players.update_one({"name": f"X-{pick_state}"}, {"$set": {"live_stats.late": {"goals": 1, "updated_at": (t0 + 400 * DAY).isoformat()}}})
    draft_id = str((await db.drafts.insert_one({"league_id": lid, "status": "completed", "picks": (
        [] if pick_state == "unused" else
        [{"overall": 5, "team_id": "OTHER" if pick_state == "traded_on" else "B", "player_id": prospect, "timestamp": (t0 + 100 * DAY).isoformat()}])})).inserted_id)
    pick_id = str((await db.draft_picks.insert_one({"league_id": lid, "draft_id": draft_id, "overall": 5, "year": 2027, "round": 1})).inserted_id)
    base = {"league_id": lid}
    await db.player_ownership_periods.insert_many([
        {**base, "team_id": "A", "player_id": star, "acquired_at": t0, "released_at": None, "source": "trade"},
        {**base, "team_id": "B", "player_id": prospect, "acquired_at": t0 + 100 * DAY, "released_at": None, "source": "draft"}])
    await db.trades.insert_one({**base, "status": "executed", "executed_at": t0.isoformat(), "proposer_team_id": "A", "target_team_id": "B",
                                "assets_offered": [{"asset_type": "pick", "pick_id": pick_id}], "assets_requested": [{"asset_type": "player", "player_id": star}]})
    return await db.leagues.find_one({"_id": __import__("bson").ObjectId(lid)})


@pytest.mark.asyncio
async def test_star_for_futures_resolves_on_what_the_futures_delivered():
    async with isolated_router_app(skill_routes) as ctx:
        league = await seed_futures_trade(ctx.db, "used")
        out = await trade_value.league_trade_values(ctx.db, league)
        # A got the star (8 goals of points); B got the pick, which became a prospect who produced 2 goals' worth
        assert out["A"]["trades"] == 1 and out["B"]["trades"] == 1 and out["A"]["pending"] == 0
        assert out["A"]["value"] > 0 > out["B"]["value"] and round(out["A"]["value"] + out["B"]["value"], 6) == 0
        assert out["B"]["worst"][0]["value"] == out["B"]["value"]


@pytest.mark.asyncio
async def test_an_unspent_pick_keeps_the_trade_pending_and_a_pick_traded_on_counts_nothing():
    async with isolated_router_app(skill_routes) as ctx:
        pending = await trade_value.league_trade_values(ctx.db, await seed_futures_trade(ctx.db, "unused"))
        assert pending["A"]["trades"] == 0 and pending["A"]["pending"] == 1 and pending["A"]["value"] == 0
        passed_on = await trade_value.league_trade_values(ctx.db, await seed_futures_trade(ctx.db, "traded_on"))
        both = passed_on["A"]["value"] + passed_on["B"]["value"]
        assert passed_on["A"]["trades"] == 1 and round(both, 6) == 0 and passed_on["A"]["value"] > 0     # B's received side produced nothing


@pytest.mark.asyncio
async def test_a_recent_trade_is_pending_even_with_no_futures():
    async with isolated_router_app(skill_routes) as ctx:
        db = ctx.db
        lid = str((await db.leagues.insert_one({"name": "Recent"})).inserted_id)
        pid = await player(db, "Vet", 2, NOW - 10 * DAY)
        await db.trades.insert_one({"league_id": lid, "status": "executed", "executed_at": (NOW - 30 * DAY).isoformat(),
                                    "proposer_team_id": "A", "target_team_id": "B", "assets_offered": [],
                                    "assets_requested": [{"asset_type": "player", "player_id": pid}]})
        out = await trade_value.league_trade_values(db, await db.leagues.find_one({"_id": __import__("bson").ObjectId(lid)}))
        assert out["A"]["pending"] == 1 and out["A"]["trades"] == 0
