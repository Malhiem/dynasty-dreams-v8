"""While a trade is processing, the receiving owner pre-sets Bench / IR / Minors for incoming players."""
from datetime import datetime, timezone

import pytest
from bson import ObjectId

from routes import trade_presets as preset_routes
from router_test_utils import isolated_router_app
from services import roster_compliance as rc
from services import trade_presets as tp

ME = "test_user_0001"          # the signed-in user of isolated_router_app


async def player(db, name, **fields):
    return str((await db.players.insert_one({"name": name, "position": "C", "games_played": 300, "salary": 1_000_000,
                                             "birth_date": "1990-01-01", **fields})).inserted_id)


async def setup_trade(db, league_fields=None, roster_size=2, status="pending"):
    """Team B (mine) trades away `gone` and receives incoming players; returns ids."""
    lid = str((await db.leagues.insert_one({"name": "L", "roster_spots": 25, "ir_slots": 1, "minors_spots": 1, **(league_fields or {})})).inserted_id)
    inj = await player(db, "Hurt", injury_status="IR")
    well = await player(db, "Well")
    kid = await player(db, "Kid", games_played=5, birth_date="2007-01-01")
    gone = await player(db, "Gone")
    keep = [await player(db, f"K{i}") for i in range(roster_size - 1)]
    b = str((await db.teams.insert_one({"league_id": lid, "name": "B", "owner_id": ME, "roster": [gone, *keep],
                                        "lineup": {gone: {"section": "forward", "slot": "C"}}})).inserted_id)
    a = str((await db.teams.insert_one({"league_id": lid, "name": "A", "owner_id": "other", "roster": [inj, well, kid]})).inserted_id)
    trade = await db.trades.insert_one({"league_id": lid, "status": status, "proposer_team_id": a, "target_team_id": b,
        "assets_offered": [{"asset_type": "player", "player_id": p} for p in (inj, well, kid)],
        "assets_requested": [{"asset_type": "player", "player_id": gone}]})
    return {"lid": lid, "a": a, "b": b, "inj": inj, "well": well, "kid": kid, "gone": gone, "trade": str(trade.inserted_id)}


def test_eligibility_rules():
    league = {"ir_eligibility_modes": ["IR"], "minors_max_age": 22, "minors_max_career_games": 25}
    assert rc.ir_eligibility({"name": "x", "injury_status": "IR"}, league)[0]
    assert not rc.ir_eligibility({"name": "x"}, league)[0]                                  # healthy
    assert not rc.ir_eligibility({"name": "x", "injury_status": "DTD"}, league)[0]          # not a status this league accepts
    young, old_ = "2007-01-01", "1990-01-01"
    ok = lambda gp, born: rc.minors_eligibility({"name": "x", "games_played": gp, "birth_date": born}, league)[0]
    assert ok(5, young)                                   # within both limits
    assert not ok(300, young)                             # young but over the games limit: loses prospect status
    assert not ok(5, old_)                                # few games but over the age limit: loses it too
    assert not rc.minors_eligibility({"name": "x", "games_played": 300, "birth_date": young, "player_type": "prospect"}, league)[0]  # a prospect flag doesn't override the limits
    assert rc.minors_eligibility({"name": "x"}, league)[0]                                  # nothing on record: counts as within the limits
    assert rc.minors_eligibility({"name": "x", "age": 30, "birth_date": young}, league)[0]  # birth date beats a stale stored age


@pytest.mark.asyncio
async def test_saving_checks_eligibility_ownership_and_space():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db)
        trade, team = await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])})
        for bad in ({s["well"]: "ir"}, {s["well"]: "minors"}, {s["gone"]: "bench"}, {s["inj"]: "taxi"}):
            with pytest.raises(Exception) as err:
                await tp.save(db, trade, team, bad)
            assert getattr(err.value, "status_code", None) == 400
        await db.leagues.update_one({"_id": ObjectId(s["lid"])}, {"$set": {"ir_slots": 0}})      # IR disabled in this league
        with pytest.raises(Exception) as err:
            await tp.save(db, trade, team, {s["inj"]: "ir"})
        assert "disabled" in str(err.value.detail)
        await db.leagues.update_one({"_id": ObjectId(s["lid"])}, {"$set": {"ir_slots": 1}})
        out = await tp.save(db, trade, team, {s["inj"]: "ir", s["kid"]: "minors"})
        by = {r["player_id"]: r for r in out["incoming"]}
        assert by[s["inj"]]["preset"] == "ir" and by[s["kid"]]["preset"] == "minors" and by[s["well"]]["preset"] == "bench"
        assert by[s["well"]]["options"]["ir"]["eligible"] is False and by[s["well"]]["options"]["ir"]["reason"]


@pytest.mark.asyncio
async def test_banner_reasons_for_roster_size_cap_and_floor():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db, {"roster_spots": 3})                         # B has 2, sends 1, receives 3 -> 4 vs 3
        out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}))
        assert not out["legal"] and {r["code"] for r in out["reasons"]} == {"too_many_players"} and out["roster_count_after"] == 4
        s = await setup_trade(db, {"salary_cap_enabled": True, "salary_cap": 3_000_000})      # 4 players at $1M after the trade
        out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}))
        assert "over_salary_cap" in {r["code"] for r in out["reasons"]} and out["salary_used_after"] > out["salary_cap"]
        s = await setup_trade(db, {"salary_cap_enabled": True, "salary_cap": 900_000_000, "cap_floor_enabled": True, "cap_floor": 800_000_000})
        out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}))
        assert "under_salary_floor" in {r["code"] for r in out["reasons"]} and "over_salary_cap" not in {r["code"] for r in out["reasons"]}
        s = await setup_trade(db)
        out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}))
        assert out["legal"] and out["reasons"] == []


@pytest.mark.asyncio
async def test_execution_applies_presets_and_defaults_to_bench_with_a_notification_when_no_longer_valid():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db)
        trade, team = await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])})
        await tp.save(db, trade, team, {s["inj"]: "ir", s["kid"]: "minors"})
        await db.players.update_one({"_id": ObjectId(s["inj"])}, {"$unset": {"injury_status": ""}})     # he healed before the trade processed
        sent = []

        async def notify(user_id, kind, title, message, league_id=None, link=None):
            sent.append((user_id, kind, message, link))
        await tp.apply_at_execution(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), notify)
        lineup = (await db.teams.find_one({"_id": ObjectId(s["b"])}))["lineup"]
        assert s["gone"] not in lineup                                              # sent away: out of the lineup
        assert lineup[s["kid"]]["section"] == "minors"                              # still valid: as chosen
        assert lineup[s["inj"]]["section"] == "bench" and lineup[s["well"]]["section"] == "bench"
        assert len(sent) == 1 and sent[0][0] == ME and sent[0][1] == "lineup_problem" and "Hurt" in sent[0][2] and "Bench" in sent[0][2]


@pytest.mark.asyncio
async def test_endpoints_are_for_receiving_owners_while_the_trade_is_processing():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        s = await setup_trade(db)
        body = (await ctx.client.get(f"/api/trades/{s['trade']}/incoming-roster")).json()
        assert [r["name"] for r in body["incoming"]] == ["Hurt", "Well", "Kid"] and body["legal"] is True
        put = await ctx.client.put(f"/api/trades/{s['trade']}/incoming-roster", json={"presets": {s["inj"]: "ir"}})
        assert put.status_code == 200 and {r["player_id"]: r["preset"] for r in put.json()["incoming"]}[s["inj"]] == "ir"
        assert (await ctx.client.put(f"/api/trades/{s['trade']}/incoming-roster", json={"presets": {s["well"]: "ir"}})).status_code == 400
        assert (await ctx.client.put(f"/api/trades/{s['trade']}/incoming-roster", json={"presets": []})).status_code == 400
        await db.teams.update_one({"_id": ObjectId(s["b"])}, {"$set": {"owner_id": "someone-else"}})
        assert (await ctx.client.get(f"/api/trades/{s['trade']}/incoming-roster")).status_code == 404       # not a receiving owner
        await db.teams.update_one({"_id": ObjectId(s["b"])}, {"$set": {"owner_id": ME}})
        await db.trades.update_one({"_id": ObjectId(s["trade"])}, {"$set": {"status": "proposed"}})
        assert (await ctx.client.get(f"/api/trades/{s['trade']}/incoming-roster")).status_code == 409


@pytest.mark.asyncio
async def test_preview_carries_the_numbers_a_trade_is_judged_on_for_both_sides():
    async with isolated_router_app(preset_routes) as ctx:
        db = ctx.db
        for cap_on in (True, False):
            s = await setup_trade(db, {"salary_cap_enabled": cap_on, "salary_cap": 50_000_000})
            await db.players.update_one({"_id": ObjectId(s["inj"])}, {"$set": {"games_played": 10, "goals": 5, "assists": 3, "points": 8,
                                                                                "fantasy_points": 20, "salary": 2_500_000}})
            await db.players.update_one({"_id": ObjectId(s["gone"])}, {"$set": {"games_played": 4, "fantasy_points": 6, "salary": 900_000}})
            out = await tp.preview(db, await db.trades.find_one({"_id": ObjectId(s["trade"])}), await db.teams.find_one({"_id": ObjectId(s["b"])}))
            got = {r["player_id"]: r["line"] for r in out["incoming"]}[s["inj"]]
            assert got["fantasy_points"] == 20 and got["fp_per_game"] == 2.0 and got["games_played"] == 10
            assert got["stats"]["goals"] == 5 and got["stats"]["assists"] == 3 and got["stats"]["points"] == 8
            sent = out["outgoing"][0]["line"]
            assert out["outgoing"][0]["name"] == "Gone" and sent["fantasy_points"] == 6 and sent["fp_per_game"] == 1.5
            assert out["cap_enabled"] is cap_on
            if cap_on:                         # cap hit = what he is paid; the sent player's is his cost on your team
                assert got["cap_hit"] == 2_500_000 and sent["cap_hit"] == 900_000
            else:                              # no cap, no salaries anywhere in the payload
                assert "cap_hit" not in got and "cap_hit" not in sent
