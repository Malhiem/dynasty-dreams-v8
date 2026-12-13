"""The trade appraiser is an internal admin tool: admin tier only, and it can appraise a real trade for a dispute."""
import pytest
from bson import ObjectId

from router_test_utils import isolated_router_app
from routes import trade_analyzer as analyzer

ADMIN = {"_id": "adm", "id": "adm", "role": "admin", "name": "Admin", "email": "a@x.com"}
CALLS = [("post", "/api/trade-analyzer/analyze", {"side_a": {"players": ["x"]}, "side_b": {"players": ["y"]}}),
         ("post", "/api/trade-analyzer/value-pick", {"round": 1}),
         ("post", "/api/trade-analyzer/value-player", {"player_id": "x"}),
         ("get", f"/api/trade-analyzer/trades/{ObjectId()}", None)]


async def player(db, name, points, **fields):
    return str((await db.players.insert_one({"name": name, "position": "C", "games_played": 50, "points": points, **fields})).inserted_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [
    {"_id": "u", "id": "u", "role": "user"},
    {"_id": "m", "id": "m", "role": "moderator", "permission_tier": "moderator"},
    {**ADMIN, "_impersonation_mode": "read_only"},
])
async def test_only_a_signed_in_admin_can_use_the_appraiser(who):
    async with isolated_router_app(analyzer, user=who) as ctx:
        for method, url, body in CALLS:
            r = await (ctx.client.post(url, json=body) if method == "post" else ctx.client.get(url))
            assert r.status_code == 403, (url, r.text)


@pytest.mark.asyncio
async def test_member_quota_endpoint_is_gone_and_picks_still_value_by_round():
    async with isolated_router_app(analyzer, user=ADMIN) as ctx:
        assert (await ctx.client.get("/api/users/me/analyzer-status")).status_code == 404
        r1 = (await ctx.client.post("/api/trade-analyzer/value-pick", json={"round": 1, "year": 2030})).json()
        r2 = (await ctx.client.post("/api/trade-analyzer/value-pick", json={"round": 2, "year": 2030})).json()
        assert r1["value"] > r2["value"] > 0
        empty = await ctx.client.post("/api/trade-analyzer/analyze", json={"side_a": {"players": []}, "side_b": {"players": ["x"]}})
        assert empty.status_code == 400


@pytest.mark.asyncio
async def test_a_side_comes_out_ahead_when_it_receives_more_than_it_sends():
    async with isolated_router_app(analyzer, user=ADMIN) as ctx:
        stud, scrub = await player(ctx.db, "Stud", 150), await player(ctx.db, "Scrub", 25)
        # side A SENDS the scrub and receives (side B sends) the stud
        r = (await ctx.client.post("/api/trade-analyzer/analyze", json={"side_a": {"players": [scrub]}, "side_b": {"players": [stud]}})).json()
        assert r["delta"] > 0 and r["winner"] == "a"
        flipped = (await ctx.client.post("/api/trade-analyzer/analyze", json={"side_a": {"players": [stud]}, "side_b": {"players": [scrub]}})).json()
        assert flipped["delta"] == -r["delta"] and flipped["winner"] == "b"
        even = (await ctx.client.post("/api/trade-analyzer/analyze", json={"side_a": {"players": [stud]}, "side_b": {"players": [stud]}})).json()
        assert even["winner"] == "tie" and even["verdict"] == "Fair Trade"


@pytest.mark.asyncio
async def test_a_real_trade_is_appraised_for_both_teams_with_what_could_not_be_valued():
    async with isolated_router_app(analyzer, user=ADMIN) as ctx:
        db = ctx.db
        stud, scrub = await player(db, "Stud", 150), await player(db, "Scrub", 25)
        league = str((await db.leagues.insert_one({"name": "Disputes League"})).inserted_id)
        ghost = str(ObjectId())
        trade = (await db.trades.insert_one({
            "league_id": league, "status": "pending", "proposer_team_id": "tA", "target_team_id": "tB",
            "proposer_team_name": "Alphas", "target_team_name": "Betas",
            "assets_offered": [{"asset_type": "player", "player_id": scrub}, {"asset_type": "pick", "pick_round": 1, "pick_year": 2030},
                               {"asset_type": "pick"}, {"asset_type": "player", "player_id": ghost, "salary_retained_pct": 25}],
            "assets_requested": [{"asset_type": "player", "player_id": stud, "salary_retained_pct": 50}]})).inserted_id
        r = await ctx.client.get(f"/api/trade-analyzer/trades/{trade}")
        assert r.status_code == 200, r.text
        body = r.json()
        a, b = body["teams"]
        assert body["trade"]["league_name"] == "Disputes League" and body["trade"]["status"] == "pending"
        assert (a["team_name"], b["team_name"]) == ("Alphas", "Betas")
        assert a["net"] == pytest.approx(-b["net"]) and a["sends_value"] == b["receives_value"]
        assert a["sends"]["picks"][0]["label"] == "2030 R1"
        stud_value = b["sends_value"]
        assert stud_value > 0 and b["net"] == pytest.approx(a["sends_value"] - stud_value)
        assert body["favored_team_id"] == ("tA" if a["net"] > 0 else "tB")
        unvalued = body["unvalued_assets"]
        assert {"kind": "player", "player_id": ghost} in unvalued and any(u["kind"] == "pick" for u in unvalued)
        assert b["retained"] == [{"player_id": stud, "pct": 50.0}] and a["retained"] == [{"player_id": ghost, "pct": 25.0}]
        assert body["values_as_of"] and any("not those from the day of the trade" in n for n in body["notes"])


@pytest.mark.asyncio
async def test_both_trade_document_shapes_are_read_and_bad_ids_are_rejected():
    async with isolated_router_app(analyzer, user=ADMIN) as ctx:
        db = ctx.db
        stud, scrub = await player(db, "Stud", 150), await player(db, "Scrub", 25)
        old = (await db.trades.insert_one({"league_id": "x", "status": "executed", "proposer_team_id": "tA", "receiver_team_id": "tB",
                                           "proposer_assets": [{"type": "player", "player_id": stud}],
                                           "receiver_assets": [{"type": "player", "player_id": scrub}]})).inserted_id
        body = (await ctx.client.get(f"/api/trade-analyzer/trades/{old}")).json()
        assert body["teams"][0]["net"] < 0 < body["teams"][1]["net"] and body["favored_team_id"] == "tB"     # tA sent the stud
        assert (await ctx.client.get(f"/api/trade-analyzer/trades/{ObjectId()}")).status_code == 404
        assert (await ctx.client.get("/api/trade-analyzer/trades/not-an-id")).status_code == 400
        bare = (await db.trades.insert_one({"league_id": "x", "status": "pending"})).inserted_id
        assert (await ctx.client.get(f"/api/trade-analyzer/trades/{bare}")).status_code == 422
