"""Across-DynaStats ownership change over a window (services/ownership_change.py) and the bulk ownership endpoint."""
from datetime import date, datetime, timedelta, timezone

import pytest
from bson import ObjectId

from routes import players as players_routes
from services import ownership_change as oc
from tests.router_test_utils import isolated_router_app, seed_league, seed_player, seed_team

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
TODAY = NOW.date()


def _day(n):
    return (TODAY - timedelta(days=n)).isoformat()


async def _snap(db, pid, days_ago, pct):
    await db.ownership_snapshots.insert_one({"player_id": pid, "snapshot_date": _day(days_ago), "global_pct": pct})


def test_window_choices_and_default():
    assert oc.parse_window(None) == "14" and oc.parse_window("") == "14"
    assert [oc.parse_window(w) for w in ("7", "14", "30", "60", "season", "SEASON")] == ["7", "14", "30", "60", "season", "season"]
    with pytest.raises(Exception) as bad:
        oc.parse_window("45")
    assert getattr(bad.value, "status_code", None) == 422


def test_season_starts_with_the_league_or_defaults_to_october_first():
    assert oc.season_start({"season_start_date": "2026-10-07"}, date(2026, 12, 14)) == date(2026, 10, 7)
    assert oc.season_start({}, date(2026, 12, 14)) == date(2026, 10, 1)
    assert oc.season_start(None, date(2027, 3, 1)) == date(2026, 10, 1)   # still last October until this October
    assert oc.season_start({"season_start_date": "garbage"}, date(2026, 12, 14)) == date(2026, 10, 1)


@pytest.mark.asyncio
async def test_change_is_in_points_against_the_snapshot_from_the_start_of_the_window():
    async with isolated_router_app(players_routes) as ctx:
        await _snap(ctx.db, "p1", 14, 12.5)
        await _snap(ctx.db, "p1", 7, 15.0)    # a closer snapshot must not be used for a 14-day window
        await _snap(ctx.db, "p2", 14, 40.0)
        got = await oc.changes(ctx.db, ["p1", "p2", "new"], {"p1": 20.0, "p2": 35.0, "new": 5.0}, "14", now=NOW)
        assert got["by_player"] == {"p1": 7.5, "p2": -5.0, "new": None}   # a player with no snapshot that day has no change
        assert got["baseline_date"] == _day(14) and got["window"] == "14"
        seven = await oc.changes(ctx.db, ["p1"], {"p1": 20.0}, "7", now=NOW)
        assert seven["by_player"]["p1"] == 5.0


@pytest.mark.asyncio
async def test_a_window_longer_than_our_history_has_no_answer_and_says_how_far_back_we_go():
    async with isolated_router_app(players_routes) as ctx:
        await _snap(ctx.db, "p1", 9, 10.0)
        got = await oc.changes(ctx.db, ["p1"], {"p1": 20.0}, "14", now=NOW)
        assert got["by_player"] == {"p1": None} and got["baseline_date"] is None and got["earliest_date"] == _day(9)
        assert (await oc.changes(ctx.db, ["p1"], {"p1": 20.0}, "7", now=NOW))["by_player"] == {"p1": 10.0}   # 7 days does fit


@pytest.mark.asyncio
async def test_a_missed_day_or_two_still_counts_but_a_big_gap_does_not():
    async with isolated_router_app(players_routes) as ctx:
        await _snap(ctx.db, "p1", 16, 10.0)     # two days before the window start: close enough
        assert (await oc.changes(ctx.db, ["p1"], {"p1": 20.0}, "14", now=NOW))["by_player"]["p1"] == 10.0
        await ctx.db.ownership_snapshots.delete_many({})
        await _snap(ctx.db, "p1", 25, 10.0)     # nothing near day 14
        assert (await oc.changes(ctx.db, ["p1"], {"p1": 20.0}, "14", now=NOW))["by_player"]["p1"] is None


@pytest.mark.asyncio
async def test_season_change_needs_a_snapshot_from_the_start_of_the_season():
    async with isolated_router_app(players_routes) as ctx:
        league = {"season_start_date": (TODAY - timedelta(days=60)).isoformat()}
        await _snap(ctx.db, "p1", 59, 4.0)      # first day we have, one day into the season
        assert (await oc.changes(ctx.db, ["p1"], {"p1": 10.0}, "season", league, NOW))["by_player"]["p1"] == 6.0
        await ctx.db.ownership_snapshots.delete_many({})
        await _snap(ctx.db, "p1", 20, 4.0)      # we only began recording well after the season began
        assert (await oc.changes(ctx.db, ["p1"], {"p1": 10.0}, "season", league, NOW))["by_player"]["p1"] is None


@pytest.mark.asyncio
async def test_bulk_ownership_returns_the_change_and_only_members_get_a_leagues_figures():
    async with isolated_router_app(players_routes) as ctx:
        league = await seed_league(ctx.db, commissioner_id="boss")
        pid = await seed_player(ctx.db, name="Starry")
        await seed_team(ctx.db, league_id=league, owner_id="member", name="A", roster=[pid])
        await seed_team(ctx.db, league_id=league, owner_id="other", name="B", roster=[])
        today = datetime.now(timezone.utc).date()
        await ctx.db.ownership_snapshots.insert_one({"player_id": pid, "snapshot_date": (today - timedelta(days=14)).isoformat(), "global_pct": 10.0})
        ctx.user.update({"_id": "member", "id": "member"})
        r = await ctx.client.post("/api/players/ownership-bulk", json={"player_ids": [pid], "league_id": league, "window": "14"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ownership"][pid]["league_pct"] == 50.0 and body["ownership"][pid]["global_pct"] == 50.0
        assert body["ownership"][pid]["global_change"] == 40.0
        assert body["change"]["window"] == "14" and body["change"]["baseline_date"]
        # default window, and a bad one
        assert (await ctx.client.post("/api/players/ownership-bulk", json={"player_ids": [pid]})).json()["change"]["window"] == "14"
        assert (await ctx.client.post("/api/players/ownership-bulk", json={"player_ids": [pid], "window": "45"})).status_code == 422
        # Someone outside the league gets no league figures, and the platform-wide ones need no league
        ctx.user.update({"_id": "stranger", "id": "stranger"})
        denied = await ctx.client.post("/api/players/ownership-bulk", json={"player_ids": [pid], "league_id": league})
        assert denied.status_code == 403
        ok = await ctx.client.post("/api/players/ownership-bulk", json={"player_ids": [pid]})
        assert ok.status_code == 200 and "league_pct" not in ok.json()["ownership"][pid]
