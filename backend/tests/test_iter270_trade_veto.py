"""Trade veto during the processing window: threshold, anonymity, voting roster, slow mode, auto-cancel vs commissioner
decision, and the season trade history."""
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

from services import trade_veto
from test_iter269_trade_journeys import COMM, U1, U2, U3, U4, journey_world, sweep


def trades_cfg(**fields):
    return {"transactions_config": {"trades": {"veto_threshold_teams": 2, "voting_system": "managers", "anonymous_voting": True,
                                               "veto_action": "auto_cancel", "veto_slow_mode_hours": 0, **fields}}}


async def pending_trade(w):
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    return tid


def test_threshold_prefers_the_team_count_and_falls_back_to_the_legacy_percentage():
    league = {"current_teams": 12, "trade_veto_threshold_pct": 50}
    assert trade_veto.threshold(league)["teams_required"] == 6                               # ceil(50% of 12)
    league["transactions_config"] = {"trades": {"veto_threshold_teams": 3}}
    assert trade_veto.threshold(league) == {"enabled": True, "pct": 25, "total_teams": 12, "teams_required": 3}
    league["transactions_config"]["trades"]["veto_threshold_teams"] = 0
    assert trade_veto.threshold(league)["enabled"] is False
    assert trade_veto.settings({"transactions_config": {"trades": {"veto_slow_mode_hours": 5}}})["slow_mode_hours"] == 0   # not a choice


@pytest.mark.asyncio
async def test_threshold_met_cancels_immediately_and_posts_to_the_season_history():
    async with journey_world(current_season_year=2026, **trades_cfg()) as w:
        tid = await pending_trade(w)
        one = await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})
        assert one["votes"]["veto"] == 1 and one["veto_threshold"]["teams_required"] == 2
        two = await w.call("post", f"/trades/{tid}/vote", U4, {"vote": "veto"})
        assert two["status"] == "vetoed"
        t = await w.trade(tid)
        assert (t["status"], t["veto_resolution"], t["season_year"], t["veto_votes"]["veto"]) == ("vetoed", "league_vote", 2026, 2)
        feed = await w.db.activity_feed.find_one({"event_type": "trade_vetoed"})
        assert feed["trade_id"] == tid and feed["season_year"] == 2026 and "vetoed by league vote" in feed["message"]
        assert any(e["event"] == "trade_vetoed" for e in w.ctx.broadcast_calls)
        for uid in (U1, U2):
            assert w.notified(uid, "trade_declined_or_vetoed_mine")
        assert w.notified(U3, "trade_vetoed_any") and not w.notified(U1, "trade_vetoed_any")
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "approve"}, expect=400)       # closed for voting


@pytest.mark.asyncio
async def test_trade_review_notice_tells_the_league_the_veto_threshold():
    async with journey_world(**trades_cfg(veto_threshold_teams=3)) as w:
        await pending_trade(w)
        assert any("3 of 4 teams must vote Veto" in n["message"] for n in w.notified(U3, "trade_accepted_any"))
        assert any("3 of 4 teams must vote Veto" in n["message"] for n in w.notified(U1))


@pytest.mark.asyncio
async def test_commissioner_decides_holds_the_trade_then_cancels_it():
    async with journey_world(**trades_cfg(veto_action="commissioner_decides")) as w:
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})
        r = await w.call("post", f"/trades/{tid}/vote", U4, {"vote": "veto"})
        assert r["veto_review"] == "awaiting_commissioner" and r.get("status") == "pending"
        t = await w.trade(tid)
        assert t["status"] == "pending" and t["veto_review"]["status"] == "awaiting_commissioner"
        assert w.notified(COMM) and w.notified(U1)                                      # commissioner and the trading teams

        await w.due(tid)
        await sweep(w.db)                                                                 # the hold stops it processing
        assert (await w.trade(tid))["status"] == "pending"
        assert w.p["star1"] in (await w.team("T1"))["roster"]
        view = await w.call("get", f"/trades/{tid}/votes", COMM)
        assert view["can_decide"] and view["veto_review"]["status"] == "awaiting_commissioner"

        await w.call("post", f"/trades/{tid}/veto-decision", U3, {"decision": "cancel"}, expect=403)
        assert (await w.call("post", f"/trades/{tid}/veto-decision", COMM, {"decision": "cancel"}))["status"] == "vetoed"
        t = await w.trade(tid)
        assert t["veto_resolution"] == "commissioner" and await w.db.activity_feed.find_one({"event_type": "trade_vetoed"})


@pytest.mark.asyncio
async def test_commissioner_can_let_a_held_trade_through_and_the_vote_cannot_hold_it_again():
    async with journey_world(**trades_cfg(veto_action="commissioner_decides")) as w:
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/veto-decision", COMM, {"decision": "allow"}, expect=400)   # nothing to allow yet
        for u in (U3, U4):
            await w.call("post", f"/trades/{tid}/vote", u, {"vote": "veto"})
        assert (await w.call("post", f"/trades/{tid}/veto-decision", COMM, {"decision": "allow"}))["veto_review"] == "overruled"
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "approve"})
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})                     # back over the threshold: stays overruled
        assert (await w.trade(tid))["veto_review"]["status"] == "overruled"
        await w.due(tid)
        await sweep(w.db)
        assert (await w.trade(tid))["status"] == "executed"


@pytest.mark.asyncio
async def test_changing_votes_back_under_the_threshold_releases_the_hold():
    async with journey_world(**trades_cfg(veto_action="commissioner_decides")) as w:
        tid = await pending_trade(w)
        for u in (U3, U4):
            await w.call("post", f"/trades/{tid}/vote", u, {"vote": "veto"})
        assert (await w.trade(tid)).get("veto_review")
        await w.call("post", f"/trades/{tid}/vote", U4, {"vote": "approve"})
        assert not (await w.trade(tid)).get("veto_review")
        await w.due(tid)
        await sweep(w.db)
        assert (await w.trade(tid))["status"] == "executed"


@pytest.mark.asyncio
async def test_slow_mode_limits_how_often_a_team_can_change_its_vote():
    async with journey_world(**trades_cfg(veto_threshold_teams=4, veto_slow_mode_hours=4)) as w:
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})                     # the first vote is never delayed
        again = await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})
        assert again["message"] == "Vote unchanged"
        r = await w.ctx.client.post(f"/api/trades/{tid}/vote", json={"vote": "approve"})
        assert r.status_code == 429 and "Slow mode" in r.json()["detail"] and int(r.headers["Retry-After"]) > 3 * 3600
        view = await w.call("get", f"/trades/{tid}/votes", U3)
        assert view["can_change_at"] and view["your_vote"] == "veto" and view["settings"]["slow_mode_hours"] == 4
        other = await w.call("get", f"/trades/{tid}/votes", U4)                               # slow mode is per team
        assert other["can_change_at"] is None
        old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
        await w.db.trades.update_one({"_id": ObjectId(tid)}, {"$set": {f"votes.ballots.{w.t['T3']}.changed_at": old}})
        changed = await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "approve"})
        assert changed["votes"] == {"approve": 1, "veto": 0}
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"}, expect=429)         # the clock restarted on the change


@pytest.mark.asyncio
async def test_slow_mode_is_off_by_default_so_votes_change_freely():
    async with journey_world(**trades_cfg(veto_threshold_teams=4)) as w:
        tid = await pending_trade(w)
        for vote in ("veto", "approve", "veto", "approve"):
            await w.call("post", f"/trades/{tid}/vote", U3, {"vote": vote})


@pytest.mark.asyncio
async def test_anonymous_voting_hides_who_voted_except_from_commissioners():
    async with journey_world(**trades_cfg(veto_threshold_teams=4)) as w:
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})
        await w.call("post", f"/trades/{tid}/vote", U4, {"vote": "approve"})
        assert "ballots" not in await w.call("get", f"/trades/{tid}/votes", U4)
        seen = (await w.call("get", f"/trades/{tid}/votes", COMM))["ballots"]
        assert {(b["team_name"], b["vote"]) for b in seen} == {("T3", "veto"), ("T4", "approve")}
        await w.db.leagues.update_one({"_id": ObjectId(w.lid)}, {"$set": {"transactions_config.trades.anonymous_voting": False}})
        shown = (await w.call("get", f"/trades/{tid}/votes", U4))["ballots"]
        assert {(b["team_name"], b["vote"]) for b in shown} == {("T3", "veto"), ("T4", "approve")}


@pytest.mark.asyncio
async def test_voting_system_decides_who_can_vote():
    async with journey_world(**trades_cfg(veto_threshold_teams=4, voting_system="managers")) as w:
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/vote", COMM, {"vote": "veto"}, expect=403)       # a commissioner with no team
        await w.db.leagues.update_one({"_id": ObjectId(w.lid)}, {"$set": {"transactions_config.trades.voting_system": "commissioners"}})
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"}, expect=403)
        assert (await w.call("post", f"/trades/{tid}/vote", COMM, {"vote": "veto"}))["votes"]["veto"] == 1
        await w.db.leagues.update_one({"_id": ObjectId(w.lid)}, {"$set": {"transactions_config.trades.voting_system": "both"}})
        assert (await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"}))["votes"]["veto"] == 2
        assert (await w.call("get", f"/trades/{tid}/votes", U4))["can_vote"] is True
        await w.call("post", f"/trades/{tid}/vote", "outsider", {"vote": "veto"}, expect=403)


@pytest.mark.asyncio
async def test_co_owners_share_one_vote():
    async with journey_world(**trades_cfg(veto_threshold_teams=4)) as w:
        await w.db.teams.update_one({"_id": ObjectId(w.t["T3"])}, {"$set": {"co_owner_ids": ["u3b"]}})
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})
        assert (await w.call("post", f"/trades/{tid}/vote", "u3b", {"vote": "veto"}))["votes"]["veto"] == 1
        assert (await w.call("post", f"/trades/{tid}/vote", "u3b", {"vote": "approve"}))["votes"] == {"approve": 1, "veto": 0}


@pytest.mark.asyncio
async def test_vetoes_disabled_never_cancel_and_trades_not_yet_accepted_cannot_be_voted_on():
    async with journey_world(**trades_cfg(veto_threshold_teams=0)) as w:
        await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
        tid = str((await w.db.trades.find_one({}))["_id"])
        await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"}, expect=400)         # still waiting for Team 2
        await w.respond(U2, tid, "accept")
        for u in (U3, U4):
            await w.call("post", f"/trades/{tid}/vote", u, {"vote": "veto"})
        assert (await w.trade(tid))["status"] == "pending"
        assert "Vetoes are disabled" in trade_veto.blurb({"current_teams": 4, **trades_cfg(veto_threshold_teams=0)})


@pytest.mark.asyncio
async def test_a_vetoed_trade_appears_in_that_seasons_trade_history():
    from routes import activity, trade_veto, trades
    from router_test_utils import isolated_router_app
    # the history route needs its own app (league_member reads the shared deps), so mount it with the veto routers
    async with isolated_router_app([trades, trade_veto, activity]) as ctx:
        league = (await ctx.db.leagues.insert_one({"name": "L", "commissioner_id": "test_user_0001", "current_teams": 4})).inserted_id
        lid = str(league)
        base = {"league_id": lid, "proposer_team_id": "a", "proposer_team_name": "A", "target_team_id": "b", "target_team_name": "B",
                "assets_offered": [], "assets_requested": [], "votes": {"veto": 2, "approve": 0, "choices": {"x": "veto", "y": "veto"}}}
        await ctx.db.trades.insert_many([
            {**base, "status": "vetoed", "season_year": 2026, "veto_resolution": "league_vote", "processed_at": "2026-12-01T00:00:00+00:00"},
            {**base, "status": "vetoed", "season_year": 2025, "veto_resolution": "commissioner", "processed_at": "2025-12-01T00:00:00+00:00"},
        ])
        r = await ctx.client.get(f"/api/leagues/{lid}/trade-history?status=vetoed&season=2026")
        assert r.status_code == 200, r.text
        rows = r.json()["trades"]
        assert [(x["season_year"], x["veto_resolution"], x["veto_count"]) for x in rows] == [(2026, "league_vote", 2)]
        assert r.json()["count"] == 1
        both = await ctx.client.get(f"/api/leagues/{lid}/trade-history?status=vetoed")
        assert both.json()["count"] == 2 and both.json()["seasons"] == [2026, 2025]
        assert {x["veto_resolution"] for x in both.json()["trades"]} == {"league_vote", "commissioner"}


@pytest.mark.asyncio
async def test_teams_in_the_trade_cannot_vote_on_it_and_their_ballots_do_not_count():
    async with journey_world(**trades_cfg(veto_threshold_teams=2)) as w:
        tid = await pending_trade(w)
        for u in (U1, U2):
            await w.call("post", f"/trades/{tid}/vote", u, {"vote": "veto"}, expect=403)
        view = await w.call("get", f"/trades/{tid}/votes", U1)
        assert view["is_party"] and not view["can_vote"] and "can't vote on it" in view["cannot_vote_reason"]
        assert view["eligible_teams"] == 2 and view["cancel"]["can_request"]
        # a ballot recorded for a team in the trade (e.g. before this rule) is ignored
        await w.db.trades.update_one({"_id": ObjectId(tid)}, {"$set": {f"votes.choices.{w.t['T1']}": "veto", f"votes.ballots.{w.t['T1']}": {"vote": "veto"}}})
        assert (await w.call("get", f"/trades/{tid}/votes", U3))["votes"] == {"approve": 0, "veto": 0}
        assert (await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"}))["votes"]["veto"] == 1
        assert (await w.trade(tid))["status"] == "pending"
        assert (await w.call("post", f"/trades/{tid}/vote", U4, {"vote": "veto"}))["status"] == "vetoed"


@pytest.mark.asyncio
async def test_a_commissioner_who_owns_a_team_in_the_trade_cannot_vote_but_can_still_decide():
    async with journey_world(**trades_cfg(voting_system="both")) as w:
        await w.db.leagues.update_one({"_id": ObjectId(w.lid)}, {"$set": {"co_commissioners": [U1]}})
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/vote", U1, {"vote": "veto"}, expect=403)
        view = await w.call("get", f"/trades/{tid}/votes", U1)
        assert view["can_decide"] and not view["can_vote"]
        assert (await w.call("post", f"/trades/{tid}/veto-decision", U1, {"decision": "cancel"}))["status"] == "vetoed"


@pytest.mark.asyncio
async def test_commissioner_opening_trade_details_is_logged_and_others_cannot():
    async with journey_world(**trades_cfg()) as w:
        tid = await pending_trade(w)
        await w.call("post", f"/trades/{tid}/commissioner-view", U3, expect=403)  # a manager, not an admin
        out = await w.call("post", f"/trades/{tid}/commissioner-view", COMM)
        assert out["logged"] is True
        rows = await w.db.activity_feed.find({"event_type": "commissioner_viewed_trade"}).to_list(5)
        assert len(rows) == 1 and rows[0]["trade_id"] == tid and "commissioner" in rows[0]["message"].lower()
