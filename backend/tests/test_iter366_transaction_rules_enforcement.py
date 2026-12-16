"""The league's transaction rules at the moment of an add or claim: claim limits, player filters, game-day lock, playoff block, re-add window."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from utils import transactions_enforce as rules

VETERAN = {"_id": ObjectId(), "name": "Veteran", "age": 31, "career_games_played": 900}
PROSPECT = {"_id": ObjectId(), "name": "Prospect", "age": 19, "career_games_played": 4}


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"rules_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def world(db, **config):
    league = {"_id": ObjectId(), "season": "2026-2027", "current_week": 3, "transactions_config": config}
    await db.leagues.insert_one(league)
    team = str((await db.teams.insert_one({"league_id": str(league["_id"]), "name": "Mine", "wins": 0, "points_for": 0})).inserted_id)
    return league, team


async def refused(coro):
    with pytest.raises(HTTPException) as caught:
        await coro
    assert caught.value.status_code in (400, 404)
    return caught.value.detail


async def add_free_agent_claims(db, team, count, week=3, season="2026-2027"):
    await db.activity_feed.insert_many([{"event_type": "roster_add", "metadata": {"team_id": team, "season": season, "week": week}} for _ in range(count)])


async def add_waiver_claims(db, team, count, week=3, season="2026-2027", status="pending"):
    await db.waiver_claims.insert_many([{"team_id": team, "season": season, "week": week, "status": status} for _ in range(count)])


def test_season_and_weekly_caps_count_free_agent_adds_and_waiver_claims_together_and_separately():
    async def scenario(db):
        league, team = await world(db, claim_limits={"season": {"total": 7, "fa": 3, "waivers": 2}, "week": {"total": 3, "fa": 2, "waivers": 1}})
        await rules.enforce_claim(db, team_id=team, league=league, player=VETERAN, tx_kind="fa")
        await add_free_agent_claims(db, team, 2, week=1)
        await add_waiver_claims(db, team, 1, week=1)
        assert "Season free-agency cap" not in await _safe_detail(rules._enforce_claim_limits(db, team, league, "waiver"))
        await add_free_agent_claims(db, team, 1, week=2)
        assert "Season free-agency cap reached (3/3)" in await refused(rules._enforce_claim_limits(db, team, league, "fa"))
        await add_waiver_claims(db, team, 1, week=2)
        assert "Season waiver cap reached (2/2)" in await refused(rules._enforce_claim_limits(db, team, league, "waiver"))
        await add_free_agent_claims(db, team, 2, week=1)
        assert "Season claim cap reached (7/7)" in await refused(rules._enforce_claim_limits(db, team, league, "waiver"))
        return True
    assert run(scenario)


async def _safe_detail(coro):
    try:
        await coro
    except HTTPException as e:
        return e.detail
    return ""


def test_weekly_caps_only_count_the_current_week():
    async def scenario(db):
        league, team = await world(db, claim_limits={"week": {"total": 3, "fa": 2, "waivers": 1}})
        await add_free_agent_claims(db, team, 9, week=1)
        assert await _safe_detail(rules._enforce_claim_limits(db, team, league, "fa")) == ""
        await add_free_agent_claims(db, team, 2, week=3)
        assert "Weekly free-agency cap reached (2/2) for week 3" in await refused(rules._enforce_claim_limits(db, team, league, "fa"))
        await add_waiver_claims(db, team, 1, week=3)
        assert "Weekly claim cap reached (3/3) for week 3" in await refused(rules._enforce_claim_limits(db, team, league, "waiver"))
        await db.waiver_claims.delete_many({})
        await db.activity_feed.delete_many({"metadata.week": 3})
        await add_waiver_claims(db, team, 1, week=3)
        assert "Weekly waiver cap reached (1/1) for week 3" in await refused(rules._enforce_claim_limits(db, team, league, "waiver"))
        await db.waiver_claims.update_many({}, {"$set": {"status": "cancelled"}})
        assert await _safe_detail(rules._enforce_claim_limits(db, team, league, "waiver")) == "", "a cancelled claim does not count"
    run(scenario)


def test_when_the_waiver_section_is_on_its_own_all_time_caps_apply_to_waiver_claims():
    async def scenario(db):
        league, team = await world(db, waiver={"enabled": True, "claim_limits": {"total": 4, "waivers": 3}})
        await add_waiver_claims(db, team, 3, week=1, season="2025-2026", status="lost")
        assert "Waiver Wire cap reached (3/3)" in await refused(rules._enforce_claim_limits(db, team, league, "waiver"))
        assert await _safe_detail(rules._enforce_claim_limits(db, team, league, "fa")) == "", "free-agent adds ignore the waiver caps"
        await add_waiver_claims(db, team, 1)
        league["transactions_config"]["waiver"]["claim_limits"]["waivers"] = None
        assert "Waiver setting cap reached (4/4)" in await refused(rules._enforce_claim_limits(db, team, league, "waiver"))
    run(scenario)


def test_injury_policies_block_the_players_they_name():
    healthy, ir, day = {"injury_status": "healthy"}, {"injury_status": "IR"}, {"status": "Day-to-Day"}
    assert [rules._player_is_injured(p, "off") for p in (healthy, ir, day)] == [False, False, False]
    assert [rules._player_is_injured(p, "any") for p in (healthy, ir, day, {})] == [False, True, True, False]
    assert [rules._player_is_injured(p, "nhl_ir") for p in (healthy, ir, day, {"injury_status": "ltir"})] == [False, True, False, True]
    assert [rules._player_is_injured(p, "all_flags") for p in (healthy, ir, day)] == [False, True, True]
    assert rules._player_is_injured(ir, "unknown-policy") is False


def test_player_filters_follow_the_global_rules_then_the_stricter_waiver_ones():
    async def scenario(db):
        league, _ = await world(db, claim_rules={"prevent_injured": "nhl_ir", "prevent_minors": True})
        injured = {**VETERAN, "injury_status": "IR"}
        assert "Claims for injured players are blocked by this league (nhl_ir)" in await refused(rules._enforce_player_filters(injured, league, "fa"))
        assert "minor-league-eligible" in await refused(rules._enforce_player_filters(PROSPECT, league, "fa"))
        await rules._enforce_player_filters(VETERAN, league, "fa")
        waiver_league, _ = await world(db, waiver={"enabled": True, "prevent_injured": "all_flags", "prevent_minors": True})
        assert "Waiver: claims for injured players (all_flags)" in await refused(rules._enforce_player_filters({**VETERAN, "injury_status": "day-to-day"}, waiver_league, "waiver"))
        assert "Waiver: claims for minor-league-eligible" in await refused(rules._enforce_player_filters(PROSPECT, waiver_league, "waiver"))
        await rules._enforce_player_filters({**VETERAN, "injury_status": "day-to-day"}, waiver_league, "fa")
        prospects_league, _ = await world(db, waiver={"enabled": True, "prevent_prospects": True})
        assert "prospects are blocked" in await refused(rules._enforce_player_filters(PROSPECT, prospects_league, "waiver"))
        await rules._enforce_player_filters(VETERAN, prospects_league, "waiver")
    run(scenario)


def test_the_game_day_lock_applies_only_once_a_game_has_started_today():
    async def scenario(db):
        league, _ = await world(db, claim_rules={"lock_at_first_game": True})
        today = datetime.now(timezone.utc).date().isoformat()
        await rules._enforce_lock_at_first_game(db, league)
        await db.games.insert_one({"game_date": today, "status": "scheduled", "period": 0})
        await rules._enforce_lock_at_first_game(db, league)
        await db.games.insert_one({"game_date": today, "status": "live", "period": 1})
        assert "at least one game has already started today" in await refused(rules._enforce_lock_at_first_game(db, league))
        open_league, _ = await world(db)
        await rules._enforce_lock_at_first_game(db, open_league)
    run(scenario)


def test_once_the_playoffs_start_only_teams_in_a_playoff_spot_may_claim_unless_the_league_allows_everyone():
    async def scenario(db):
        league, _ = await world(db, claim_rules={"allow_non_playoff_teams_claims": False})
        league.update(playoff_teams=2, playoff_start_week=5)
        lid = str(league["_id"])
        contenders = [str((await db.teams.insert_one({"league_id": lid, "name": n, "wins": w, "points_for": 100})).inserted_id) for n, w in (("First", 9), ("Second", 8))]
        out = (await db.teams.insert_one({"league_id": lid, "name": "Out", "wins": 1, "points_for": 50}))
        out_team = await db.teams.find_one({"_id": out.inserted_id})
        await rules._enforce_non_playoff_block(db, league, out_team)
        league["current_week"] = 5
        assert "Non-playoff teams are blocked" in await refused(rules._enforce_non_playoff_block(db, league, out_team))
        await rules._enforce_non_playoff_block(db, league, await db.teams.find_one({"_id": ObjectId(contenders[1])}))
        league["playoff_teams"] = 0
        await rules._enforce_non_playoff_block(db, league, out_team)
        league["playoff_teams"] = 2
        league["transactions_config"]["claim_rules"]["allow_non_playoff_teams_claims"] = True
        await rules._enforce_non_playoff_block(db, league, out_team)
    run(scenario)


def test_the_re_add_window_blocks_a_player_the_team_just_dropped():
    async def scenario(db):
        league, team = await world(db, waiver={"enabled": True, "abuse_window_enabled": True, "abuse_window_days": 3})
        pid = str(VETERAN["_id"])
        await rules._enforce_abuse_window(db, team, league, pid, "fa")
        await db.activity_feed.insert_one({"event_type": "roster_drop", "created_at": datetime.now(timezone.utc) - timedelta(days=5), "metadata": {"team_id": team, "player_id": pid}})
        await rules._enforce_abuse_window(db, team, league, pid, "fa")
        await db.activity_feed.insert_one({"event_type": "roster_drop", "created_at": datetime.now(timezone.utc) - timedelta(days=1), "metadata": {"team_id": team, "player_id": pid}})
        assert "dropped them within the last 3 day(s)" in await refused(rules._enforce_abuse_window(db, team, league, pid, "waiver"))
        await rules._enforce_abuse_window(db, team, league, "someone-else", "fa")
        off, _ = await world(db)
        await rules._enforce_abuse_window(db, team, off, pid, "fa")
    run(scenario)


def test_an_add_runs_every_gate_in_order_and_a_drop_only_the_lock_and_playoff_gates():
    async def scenario(db):
        league, team = await world(db, claim_limits={"season": {"total": 1}}, claim_rules={"prevent_minors": True})
        await rules.enforce_claim(db, team_id=team, league=league, player=VETERAN, tx_kind="fa")
        assert "minor-league-eligible" in await refused(rules.enforce_claim(db, team_id=team, league=league, player=PROSPECT, tx_kind="fa"))
        await add_free_agent_claims(db, team, 1)
        assert "Season claim cap" in await refused(rules.enforce_claim(db, team_id=team, league=league, player=PROSPECT, tx_kind="fa")), "limits are checked before player filters"
        assert await refused(rules.enforce_claim(db, team_id=str(ObjectId()), league=league, player=VETERAN, tx_kind="fa")) == "Team not found"
        await rules.enforce_drop(db, team_id=team, league=league)
        assert await refused(rules.enforce_drop(db, team_id=str(ObjectId()), league=league)) == "Team not found"
    run(scenario)
