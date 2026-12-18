"""Trade block access rules and the league retention tab (routes/trade_block.py, services/trade_block.py)."""
import os
import sys

import pytest
from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes import trade_block as trade_block_routes  # noqa: E402
from tests.router_test_utils import isolated_router_app, seed_league, seed_player, seed_team  # noqa: E402

ME = "test_user_0001"


def _as(ctx, uid):
    ctx.user.update({"_id": uid, "id": uid})


async def _world(ctx, *, extra=None, **league):
    """A league commissioned by someone else with my team (holding one player and one pick) and a rival team."""
    league_id = await seed_league(ctx.db, commissioner_id="boss", **league)
    if extra:
        await ctx.db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": extra})
    mine_player, theirs_player = await seed_player(ctx.db, name="Mine"), await seed_player(ctx.db, name="Theirs")
    mine = await seed_team(ctx.db, league_id=league_id, owner_id=ME, name="Mine", roster=[mine_player])
    rival = await seed_team(ctx.db, league_id=league_id, owner_id="rival", name="Rival", roster=[theirs_player])
    my_pick = str((await ctx.db.draft_picks.insert_one({"league_id": league_id, "year": 2027, "round": 1, "current_team_id": mine})).inserted_id)
    rival_pick = str((await ctx.db.draft_picks.insert_one({"league_id": league_id, "year": 2027, "round": 2, "current_team_id": rival})).inserted_id)
    return dict(league=league_id, mine=mine, rival=rival, my_player=mine_player, their_player=theirs_player, my_pick=my_pick, rival_pick=rival_pick)


@pytest.mark.asyncio
async def test_you_can_list_your_own_players_and_picks():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx)
        player = await ctx.client.post("/api/trade-block", json={"item_type": "player", "league_id": w["league"], "team_id": w["mine"], "player_id": w["my_player"]})
        assert player.status_code == 200, player.text
        # The web picks list sends only the team; the league comes from the team.
        pick = await ctx.client.post("/api/trade-block", json={"item_type": "pick", "team_id": w["mine"], "pick_id": w["my_pick"]})
        assert pick.status_code == 200, pick.text
        assert pick.json()["league_id"] == w["league"] and pick.json()["name"] == "2027 R1"


@pytest.mark.asyncio
async def test_you_cannot_list_for_another_team_or_what_you_do_not_own():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx)
        post = lambda **b: ctx.client.post("/api/trade-block", json={"league_id": w["league"], **b})
        assert (await post(item_type="player", team_id=w["rival"], player_id=w["their_player"])).status_code == 403
        assert (await post(item_type="player", team_id=w["mine"], player_id=w["their_player"])).status_code == 400
        assert (await post(item_type="pick", team_id=w["mine"], pick_id=w["rival_pick"])).status_code == 400
        assert (await post(item_type="player", team_id="not-an-id", player_id=w["my_player"])).status_code == 400
        assert await ctx.db.trade_block.count_documents({}) == 0


@pytest.mark.asyncio
async def test_commissioner_mode_gives_no_say_over_another_teams_block():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx)
        _as(ctx, "boss")  # the league's commissioner, who owns no team
        r = await ctx.client.post("/api/trade-block", json={"item_type": "player", "league_id": w["league"], "team_id": w["rival"], "player_id": w["their_player"]})
        assert r.status_code == 403
        no_team = await ctx.client.post("/api/trade-block", json={"item_type": "player", "league_id": w["league"], "player_id": w["their_player"]})
        assert no_team.status_code == 403 and "team" in no_team.json()["detail"].lower()
        # An item on the rival's team can't be removed by the commissioner either.
        _as(ctx, "rival")
        item = (await ctx.client.post("/api/trade-block", json={"item_type": "player", "league_id": w["league"], "team_id": w["rival"], "player_id": w["their_player"]})).json()["_id"]
        _as(ctx, "boss")
        assert (await ctx.client.delete(f"/api/trade-block/{item}")).status_code == 403
        # ...but the commissioner can still see it.
        assert len((await ctx.client.get(f"/api/trade-block?league_id={w['league']}")).json()) == 1


@pytest.mark.asyncio
async def test_outsiders_cannot_list_or_read_a_leagues_trade_block():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx)
        _as(ctx, "stranger")
        assert (await ctx.client.post("/api/trade-block", json={"item_type": "player", "league_id": w["league"], "team_id": w["mine"], "player_id": w["my_player"]})).status_code == 403
        assert (await ctx.client.get(f"/api/trade-block?league_id={w['league']}")).status_code == 403
        assert (await ctx.client.get(f"/api/leagues/{w['league']}/trade-block-summary")).status_code == 403
        assert (await ctx.client.get(f"/api/teams/{w['mine']}/trade-block-note")).status_code == 403
        assert (await ctx.client.get(f"/api/leagues/{w['league']}/trade-block/retention")).status_code == 403


@pytest.mark.asyncio
async def test_co_owners_share_one_listing_per_team():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx)
        await ctx.db.teams.update_one({"_id": ObjectId(w["mine"])}, {"$set": {"co_owner_ids": ["co"]}})
        body = {"item_type": "player", "league_id": w["league"], "team_id": w["mine"], "player_id": w["my_player"]}
        _as(ctx, "co")
        item = await ctx.client.post("/api/trade-block", json=body)
        assert item.status_code == 200
        _as(ctx, ME)
        # The team's owner can't list the same player again, and can take the co-owner's listing off.
        assert (await ctx.client.post("/api/trade-block", json=body)).status_code == 400
        assert (await ctx.client.delete(f"/api/trade-block/{item.json()['_id']}")).status_code == 200


async def _retain(ctx, w, *, amount, player, to, year=2026, pct=50):
    await ctx.db.salary_retentions.insert_one({
        "league_id": w["league"], "retainer_team_id": w["mine"], "receiver_team_id": to, "player_id": player,
        "amount": amount, "pct": pct, "season_year": year, "status": "active", "trade_id": "t1"})


@pytest.mark.asyncio
async def test_retention_tab_lists_what_each_team_has_retained():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx, salary_cap_enabled=True, extra={"salary_retention_enabled": True, "current_season_year": 2026})
        await ctx.db.teams.update_one({"_id": ObjectId(w["rival"])}, {"$set": {"salary_retention_pref": "willing_to_retain"}})
        await _retain(ctx, w, amount=1_250_000, player=w["their_player"], to=w["rival"])
        body = (await ctx.client.get(f"/api/leagues/{w['league']}/trade-block/retention")).json()
        assert body["salary_cap_enabled"] is True
        by = {t["team_name"]: t for t in body["teams"]}
        assert [t["team_name"] for t in body["teams"]][0] == "Mine"  # teams that retain come first
        assert by["Mine"]["retained_total"] == 1_250_000 and by["Mine"]["slots_used"] == 1
        entry = by["Mine"]["retained"][0]
        assert (entry["player_name"], entry["pct"], entry["traded_to_team_name"]) == ("Theirs", 50, "Rival")
        assert by["Rival"]["retained"] == [] and by["Rival"]["preference"] == "willing_to_retain"
        assert by["Mine"]["preference"] == "no_preference"


@pytest.mark.asyncio
async def test_retention_tab_has_no_figures_without_a_salary_cap():
    async with isolated_router_app(trade_block_routes) as ctx:
        w = await _world(ctx, extra={"current_season_year": 2026})  # no cap
        await _retain(ctx, w, amount=1_000_000, player=w["their_player"], to=w["rival"])
        body = (await ctx.client.get(f"/api/leagues/{w['league']}/trade-block/retention")).json()
        assert body == {"salary_cap_enabled": False, "teams": []}
