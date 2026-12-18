"""Trade card: league-scored stats, last-30/7-day windows, retention in totals, picks, and the pre-proposal retention check."""
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException

from routes import trade_presets as preset_routes
from router_test_utils import isolated_router_app
from services import player_lines as pl
from services import salary_policy as sp
from services import trade_presets as tp
from tests.test_iter264_trade_presets import ME, player, setup_trade

CONFIG = {"skater_scoring": {"goals": 3, "blocks": 0.5, "hits": 0.2, "takeaways": 0.5, "giveaways": -0.5, "shots_on_goal": 0.1}}


def fantasy(values, config):
    return sum(float(values.get(k) or 0) * w for k, w in (config.get("skater_scoring") or {}).items())


def test_scored_line_shows_every_league_category_through_aliases():
    p = {"_id": ObjectId(), "name": "P", "position": "C", "games_played": 10, "goals": 4, "blocked_shots": 20, "hits": 30, "shots": 50}
    line = pl.player_line(p, "season", CONFIG, fantasy)
    by = {r["key"]: r["value"] for r in line["scored"]}
    assert by["blocks"] == 20 and by["hits"] == 30 and by["shots_on_goal"] == 50 and by["goals"] == 4
    assert by["takeaways"] is None and by["giveaways"] is None            # not tracked on the season record: shown as unavailable
    assert line["fantasy_points"] == 4 * 3 + 20 * 0.5 + 30 * 0.2 + 50 * 0.1   # aliased categories count toward FP
    assert [r["abbr"] for r in line["scored"]][:2] == ["G", "SOG"]


def test_categories_with_zero_weight_are_not_shown():
    p = {"_id": ObjectId(), "name": "P", "position": "C", "goals": 4, "hits": 9}
    line = pl.player_line(p, "season", {"skater_scoring": {"goals": 1, "hits": 0}}, fantasy)
    assert [r["key"] for r in line["scored"]] == ["goals"]


@pytest.mark.asyncio
async def test_windows_come_from_game_logs():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        pid = await player(db, "Hot")
        now = datetime.now(timezone.utc)
        for days, goals, blocks, takeaways in ((2, 1, 2, 1), (20, 2, 1, 0), (60, 5, 5, 5)):
            await db.player_game_logs.insert_one({"player_id": pid, "date_dt": now - timedelta(days=days), "goals": goals,
                                                  "blocks": blocks, "takeaways": takeaways})
        out = await pl.window_lines(db, [await db.players.find_one({"_id": ObjectId(pid)})], CONFIG, fantasy)
        l7, l30 = out[pid]["l7"], out[pid]["l30"]
        assert l7["games_played"] == 1 and l30["games_played"] == 2          # the 60-day-old game is outside both
        assert l30["fantasy_points"] == (1 + 2) * 3 + (2 + 1) * 0.5 + (1 + 0) * 0.5
        assert {r["key"]: r["value"] for r in l7["scored"]}["blocks"] == 2
        none = await pl.window_lines(db, [{"_id": ObjectId(), "position": "C"}], CONFIG, fantasy)
        assert list(none.values())[0] == {"l30": None, "l7": None}            # no games: a missing window, not zeros


@pytest.mark.asyncio
async def test_retention_limits_checked_before_proposal():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db)
        trade = await db.trades.find_one({"_id": ObjectId(s["trade"])})
        trade["assets_offered"][0]["salary_retained_pct"] = 25
        assert await sp.check_retention_limits(db, {**trade, "assets_offered": [{**trade["assets_offered"][0], "salary_retained_pct": 0}]}) == []
        with pytest.raises(HTTPException) as err:                                       # disabled in the league
            await sp.check_retention_limits(db, trade)
        assert err.value.status_code == 400 and "disabled" in err.value.detail
        lid = ObjectId(s["lid"])
        await db.leagues.update_one({"_id": lid}, {"$set": {"salary_retention_enabled": True, "salary_retention_max_pct": 20}})
        with pytest.raises(HTTPException) as err:                                       # 25% over a 20% maximum
            await sp.check_retention_limits(db, trade)
        assert "at most 20%" in err.value.detail
        await db.leagues.update_one({"_id": lid}, {"$set": {"salary_retention_max_pct": 50, "salary_retention_slots": 0}})
        with pytest.raises(HTTPException) as err:                                       # the sender has no slot to spend
            await sp.check_retention_limits(db, trade)
        assert "no salary retention slots" in err.value.detail
        await db.leagues.update_one({"_id": lid}, {"$set": {"salary_retention_slots": 3}})
        rows = await sp.check_retention_limits(db, trade)
        assert len(rows) == 1 and rows[0]["retainer_team_id"] == s["a"] and rows[0]["receiver_team_id"] == s["b"]
        assert rows[0]["amount"] == 250_000.0                                          # 25% of a $1M price


@pytest.mark.asyncio
async def test_preview_totals_include_retention_and_list_picks():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db, {"salary_cap_enabled": True, "salary_cap": 90_000_000, "salary_retention_enabled": True})
        pick = str((await db.draft_picks.insert_one({"league_id": s["lid"], "year": 2028, "round": 2})).inserted_id)
        await db.trades.update_one({"_id": ObjectId(s["trade"])}, {"$set": {
            "assets_offered": [{"asset_type": "player", "player_id": s["well"], "salary_retained_pct": 50},
                               {"asset_type": "player", "player_id": s["inj"]}, {"asset_type": "player", "player_id": s["kid"]},
                               {"asset_type": "pick", "pick_id": pick}]}})
        out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}), fantasy)
        well = next(r for r in out["incoming"] if r["player_id"] == s["well"])["line"]
        assert well["cap_hit"] == 1_000_000 and well["retained_by_sender"] == 500_000 and well["cap_charge"] == 500_000
        assert out["incoming_picks"] == [{"pick_id": pick, "label": "2028 round 2"}] and out["outgoing_picks"] == []
        assert set(well["windows"]) == {"l30", "l7"}


@pytest.mark.asyncio
async def test_proposal_endpoint_rejects_retention_the_league_does_not_allow():
    """Live API: a proposal carrying salary retention is refused up front when the league disables or caps it."""
    import os
    from httpx import AsyncClient
    from motor.motor_asyncio import AsyncIOMotorClient
    from tests.test_iter231h_trade_state_machine import BASE, _setup_two_team_league

    async with AsyncClient(base_url=BASE) as client:
        s = await _setup_two_team_league(client)
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[os.environ["DB_NAME"]]
        try:
            mine = str((await db.players.insert_one({"name": "Mine", "position": "C", "salary": 2_000_000})).inserted_id)
            await db.teams.update_one({"_id": ObjectId(s["team_a_id"])}, {"$set": {"roster": [mine]}})

            def body(pct):
                return {"league_id": s["league_id"], "target_team_id": s["team_b_id"], "assets_requested": [],
                        "assets_offered": [{"asset_type": "player", "player_id": mine, "salary_retained_pct": pct}]}
            headers = {"Authorization": f"Bearer {s['token_a']}"}
            r = await client.post("/api/trades", headers=headers, json=body(25))
            assert r.status_code == 400 and "disabled" in r.text
            await db.leagues.update_one({"_id": ObjectId(s["league_id"])}, {"$set": {"salary_retention_enabled": True, "salary_retention_max_pct": 20}})
            r = await client.post("/api/trades", headers=headers, json=body(25))
            assert r.status_code == 400 and "at most 20%" in r.text
            assert await db.trades.count_documents({"league_id": s["league_id"]}) == 0      # nothing was saved
            r = await client.post("/api/trades", headers=headers, json=body(10))
            assert r.status_code == 200, r.text
        finally:
            mongo.close()


@pytest.mark.asyncio
async def test_prospect_badge_uses_the_player_pool_rule_for_both_sides():
    """The trade card's `minor_eligible` is the shared rule behind the Sprout badge on rosters and the player pool."""
    from utils.roster_rules import compute_minor_eligible
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db)
        await db.players.update_one({"_id": ObjectId(s["inj"])}, {"$set": {"minor_eligible": True, "age": 30, "career_games_played": 900}})
        await db.players.update_one({"_id": ObjectId(s["well"])}, {"$set": {"age": 30, "career_games_played": 900}})
        await db.players.update_one({"_id": ObjectId(s["kid"])}, {"$set": {"age": 19, "career_games_played": 3}})
        await db.players.update_one({"_id": ObjectId(s["gone"])}, {"$set": {"birth_date": "2007-01-01", "career_games_played": 3}})
        out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}), fantasy)
        flags = {r["player_id"]: r["line"]["minor_eligible"] for r in out["incoming"]}
        assert flags == {s["inj"]: False, s["well"]: False, s["kid"]: True}   # `inj` is a flagged prospect over the limits: no badge
        assert out["outgoing"][0]["line"]["minor_eligible"] is True
        ages = {r["player_id"]: (r["line"]["age"], r["line"]["birth_date"]) for r in out["incoming"]}
        year = datetime.now(timezone.utc).year
        assert ages[s["well"]][1] == "1990-01-01" and ages[s["well"]][0] in (year - 1990, year - 1990 - 1)
        assert ages[s["kid"]][1] is not None and ages[s["kid"]][0] < 25
        assert out["outgoing"][0]["line"]["birth_date"] == "2007-01-01"
        league = await db.leagues.find_one({"_id": ObjectId(s["lid"])})
        for pid, flag in flags.items():
            assert compute_minor_eligible(await db.players.find_one({"_id": ObjectId(pid)}), league) is flag


def test_prospect_who_ages_out_in_minors_makes_the_roster_illegal():
    """A minors player past the league's age or games limit (prospect flag or not) is reported, so the banner shows."""
    from services.roster_compliance import roster_reasons
    league = {"minors_max_age": 25, "minors_max_career_games": 100}
    born = lambda years: f"{datetime.now(timezone.utc).year - years}-01-01"
    players = {
        "ok": {"name": "Ok", "player_type": "prospect", "birth_date": born(22), "career_games_played": 40},
        "many": {"name": "Many", "player_type": "prospect", "birth_date": born(24), "career_games_played": 101},   # 24 but 101 GP
        "old": {"name": "Old", "player_type": "prospect", "birth_date": born(27), "career_games_played": 3},
    }
    lineup = {pid: {"section": "minors", "slot": "MIN"} for pid in players}
    reasons = roster_reasons(league, list(players), lineup, players)
    assert sorted(r["player_id"] for r in reasons if r["code"] == "minor_ineligible") == ["many", "old"]
    assert not roster_reasons(league, ["ok"], {"ok": lineup["ok"]}, {"ok": players["ok"]})


@pytest.mark.asyncio
async def test_compliance_loader_carries_the_fields_minors_eligibility_needs():
    from services.roster_compliance import load_players, roster_reasons
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        pid = await player(db, "Veteran", birth_date="2002-03-01", career_games_played=101)   # 24 years old, 101 career games
        loaded = await load_players(db, [pid])
        league = {"minors_max_age": 25, "minors_max_career_games": 100}
        reasons = roster_reasons(league, [pid], {pid: {"section": "minors", "slot": "MIN"}}, loaded)
        assert [r["code"] for r in reasons] == ["minor_ineligible"]


def test_age_reads_every_birth_date_field_the_app_writes():
    """The NHL sync writes `birth_date`; the draft-class sync and admin add/import write `date_of_birth`."""
    from utils.roster_rules import compute_minor_eligible, player_age
    year = datetime.now(timezone.utc).year
    league = {"minors_max_age": 25, "minors_max_career_games": 100}
    old = {"date_of_birth": f"{year - 30}-01-01"}
    assert player_age(old) == 29 or player_age(old) == 30
    assert not compute_minor_eligible(old, league)
    assert compute_minor_eligible({"date_of_birth": f"{year - 19}-01-01"}, league)
    assert player_age({}) is None


@pytest.mark.asyncio
async def test_age_and_dob_reach_the_pool_profile_and_trade_assets():
    """Live API: the player pool and the profile return age + birth date (from either stored field), and a trade
    asset's age is computed from the birth date rather than a stale stored age."""
    import os
    from httpx import AsyncClient
    from motor.motor_asyncio import AsyncIOMotorClient
    from tests.test_iter231h_trade_state_machine import BASE, _setup_two_team_league

    year = datetime.now(timezone.utc).year
    async with AsyncClient(base_url=BASE, timeout=30) as client:
        s = await _setup_two_team_league(client)
        db = AsyncIOMotorClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
        headers = {"Authorization": f"Bearer {s['token_a']}"}
        pid = str((await db.players.insert_one({"name": "Zz Agecheck", "position": "C", "date_of_birth": f"{year - 21}-01-01",
                                                "age": 40, "player_type": "skater", "salary": 1_000_000})).inserted_id)
        r = await client.get(f"/api/players/{pid}", headers=headers)
        assert r.status_code == 200
        body = r.json()
        assert body["birth_date"] == f"{year - 21}-01-01" and body["age"] in (20, 21)       # birth date beats the stale 40
        r = await client.get("/api/players", headers=headers, params={"search": "Zz Agecheck", "league_id": s["league_id"]})
        rows = r.json().get("players") if isinstance(r.json(), dict) else r.json()
        row = next(p for p in rows if str(p.get("_id") or p.get("id")) == pid)
        assert row["age"] in (20, 21) and row["birth_date"] == f"{year - 21}-01-01"
        from routes.trade_hydration import _compute_age
        assert _compute_age({"birth_date": f"{year - 30}-01-01", "age": 99}) in (29, 30)
        assert _compute_age({}) == 0


def test_minors_limits_come_from_league_administration_settings():
    """League Administration -> Rosters sets prospect_max_age / prospect_max_career_games (defaults 24 / 100)."""
    from utils.roster_rules import compute_minor_eligible, minors_limits
    assert minors_limits({}) == (24, 100)
    assert minors_limits({"prospect_max_age": 25, "prospect_max_career_games": 150}) == (25, 150)
    assert minors_limits({"minors_max_age": 22, "minors_max_career_games": 25}) == (22, 25)           # legacy fields, no UI
    assert minors_limits({"prospect_max_age": 25, "minors_max_age": 22}) == (25, 100)  # the UI value wins
    year = datetime.now(timezone.utc).year
    p = {"birth_date": f"{year - 25}-01-01", "career_games_played": 101}                               # 25y, 101 GP
    assert not compute_minor_eligible(p, {"prospect_max_age": 25, "prospect_max_career_games": 100})   # over the games limit
    assert compute_minor_eligible(p, {"prospect_max_age": 26, "prospect_max_career_games": 150})
