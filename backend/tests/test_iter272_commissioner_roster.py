"""A commissioner dropping/adding on a team's behalf (routes/roster.py, services/commissioner_roster.py)."""
import pytest
from bson import ObjectId

from routes import roster as roster_routes
from tests.router_test_utils import isolated_router_app, seed_league, seed_player, seed_team

ME = "test_user_0001"


def _as(ctx, uid, **extra):
    ctx.user.update({"_id": uid, "id": uid, "name": extra.pop("name", uid), **extra})


async def _world(ctx, **league_fields):
    league_id = await seed_league(ctx.db, commissioner_id="boss")
    if league_fields:
        await ctx.db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": league_fields})
    held = await seed_player(ctx.db, name="Held")
    free = await seed_player(ctx.db, name="Free")
    taken = await seed_player(ctx.db, name="Taken")
    team = await seed_team(ctx.db, league_id=league_id, owner_id="owner", name="Owner FC", roster=[held])
    other = await seed_team(ctx.db, league_id=league_id, owner_id="rival", name="Rival FC", roster=[taken])
    notes = []

    async def notify(uid, kind, title, body, league, link=None):
        notes.append((str(uid), title, body))

    roster_routes._deps["create_notification"] = notify
    return dict(league=league_id, team=team, other=other, held=held, free=free, taken=taken, notes=notes)


@pytest.mark.asyncio
async def test_commissioner_drops_for_the_team_with_an_audit_trail_and_owner_notice():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx)
        _as(ctx, "boss", name="Boss")
        r = await ctx.client.post(f"/api/roster/{w['team']}/drop", json={"player_id": w["held"], "as_commissioner": True})
        assert r.status_code == 200, r.text
        assert (await ctx.db.teams.find_one({"_id": ObjectId(w["team"])}))["roster"] == []
        drop = [a for a in ctx.activity_calls if a["event_type"] == "roster_drop"][-1]
        assert drop["metadata"]["commissioner_action"] is True and drop["metadata"]["acted_by"] == "boss"
        assert "commissioner" in drop["message"].lower()
        assert [(u, t) for u, t, _ in w["notes"] if t == "Commissioner dropped a player"] == [("owner", "Commissioner dropped a player")]


@pytest.mark.asyncio
async def test_nobody_else_can_drop_for_a_team_and_a_commissioner_must_say_so():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx)
        url = f"/api/roster/{w['team']}/drop"
        _as(ctx, "boss")
        assert (await ctx.client.post(url, json={"player_id": w["held"]})).status_code == 403  # no as_commissioner
        _as(ctx, "rival")  # another manager in the league, not a commissioner
        assert (await ctx.client.post(url, json={"player_id": w["held"], "as_commissioner": True})).status_code == 403
        _as(ctx, "stranger")
        assert (await ctx.client.post(url, json={"player_id": w["held"], "as_commissioner": True})).status_code == 403
        assert (await ctx.db.teams.find_one({"_id": ObjectId(w["team"])}))["roster"] == [w["held"]]


@pytest.mark.asyncio
async def test_co_commissioner_can_act_and_an_owner_still_drops_normally():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx)
        await ctx.db.leagues.update_one({"_id": ObjectId(w["league"])}, {"$set": {"co_commissioners": ["deputy"]}})
        _as(ctx, "deputy")
        assert (await ctx.client.post(f"/api/roster/{w['team']}/drop", json={"player_id": w["held"], "as_commissioner": True})).status_code == 200
        _as(ctx, "owner")
        await ctx.db.teams.update_one({"_id": ObjectId(w["team"])}, {"$set": {"roster": [w["held"]]}})
        assert (await ctx.client.post(f"/api/roster/{w['team']}/drop", json={"player_id": w["held"]})).status_code == 200
        # An owner's own drop is not a commissioner action and tells no one.
        assert not any(t == "Commissioner dropped a player" for _, t, _ in w["notes"][1:])


@pytest.mark.asyncio
async def test_commissioner_override_skips_the_force_replacement_rule_the_owner_must_follow():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx, transactions_config={"waiver": {"enabled": True, "force_claim_on_drop": True}})
        _as(ctx, "owner")
        assert (await ctx.client.post(f"/api/roster/{w['team']}/drop", json={"player_id": w["held"]})).status_code == 400
        _as(ctx, "boss")
        assert (await ctx.client.post(f"/api/roster/{w['team']}/drop", json={"player_id": w["held"], "as_commissioner": True})).status_code == 200


@pytest.mark.asyncio
async def test_commissioner_adds_a_free_agent_but_not_one_another_team_holds():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx)
        _as(ctx, "boss", name="Boss")
        url = f"/api/roster/{w['team']}/add"
        taken = await ctx.client.post(url, json={"player_id": w["taken"], "as_commissioner": True})
        assert taken.status_code == 400 and "Rival FC" in taken.json()["detail"]
        ok = await ctx.client.post(url, json={"player_id": w["free"], "as_commissioner": True})
        assert ok.status_code == 200, ok.text
        assert w["free"] in (await ctx.db.teams.find_one({"_id": ObjectId(w["team"])}))["roster"]
        add = [a for a in ctx.activity_calls if a["event_type"] == "roster_add"][-1]
        assert add["metadata"]["commissioner_action"] is True
        assert any(t == "Commissioner added a player" for _, t, _ in w["notes"])


@pytest.mark.asyncio
async def test_a_full_roster_still_blocks_a_commissioner_add():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx, roster_spots=1)
        _as(ctx, "boss")
        r = await ctx.client.post(f"/api/roster/{w['team']}/add", json={"player_id": w["free"], "as_commissioner": True})
        assert r.status_code == 400 and "Roster full" in r.json()["detail"]
        _as(ctx, "rival")
        assert (await ctx.client.post(f"/api/roster/{w['team']}/add", json={"player_id": w["free"], "as_commissioner": True})).status_code == 403


@pytest.mark.asyncio
async def test_an_owner_cannot_add_a_player_another_team_holds():
    async with isolated_router_app(roster_routes) as ctx:
        w = await _world(ctx)
        _as(ctx, "owner")
        url = f"/api/roster/{w['team']}/add"
        taken = await ctx.client.post(url, json={"player_id": w["taken"]})
        assert taken.status_code == 400 and "Rival FC" in taken.json()["detail"]
        assert w["taken"] not in (await ctx.db.teams.find_one({"_id": ObjectId(w["team"])}))["roster"]
        assert w["taken"] in (await ctx.db.teams.find_one({"_id": ObjectId(w["other"])}))["roster"]   # still with the rival
        ok = await ctx.client.post(url, json={"player_id": w["free"]})
        assert ok.status_code == 200, ok.text
