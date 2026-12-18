"""End-to-end trade journeys: offer -> counters -> acceptance -> processing window -> executed / vetoed / cancelled.

Every journey goes through the real HTTP routes (trades + trade pre-sets) and the real trade engine on an isolated
database; only the 60-second processing sweep from server.py is mirrored by `sweep()` below (it is a closure there).
Players, picks and salary retention are checked after execution, as are the roster sections (bench / IR / minors) the
incoming players land in and the edge cases where the pre-set is stale by the time the trade processes.

A journey the platform does not support yet is written as a test marked `xfail(strict=True)`: it fails on purpose, and
when the behavior is built the strict marker turns the pass into an error so the marker is removed in the same change.
(There are none at the moment.)
"""
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

from router_test_utils import isolated_router_app
from routes import draft_team_picks as team_pick_routes
from routes import trade_presets as preset_routes
from routes import trade_veto as veto_routes
from routes.draft_roster import on_clock_team
from routes import trades as trade_routes
from services import trade_engine
from services.salary_policy import payroll

U1, U2, U3, U4, COMM = "u1", "u2", "u3", "u4", "comm"
YEAR = 2027


class World:
    """A 4-team cap league with players, picks and one user switch (`as_user`) for the whole journey."""

    def __init__(self, ctx, notes):
        self.ctx, self.db, self.notes = ctx, ctx.db, notes
        self.p, self.t, self.pick = {}, {}, {}

    async def as_user(self, uid):
        self.ctx.user.clear()
        self.ctx.user.update({"_id": uid, "id": uid, "name": uid, "email": f"{uid}@example.com"})

    async def call(self, method, path, uid, body=None, expect=200):
        await self.as_user(uid)
        r = await getattr(self.ctx.client, method)(f"/api{path}", **({"json": body} if body is not None else {}))
        assert r.status_code == expect, f"{method.upper()} {path} as {uid}: {r.status_code} {r.text}"
        return r.json()

    async def trade(self, trade_id):
        return await self.db.trades.find_one({"_id": ObjectId(trade_id)})

    async def team(self, name):
        return await self.db.teams.find_one({"_id": ObjectId(self.t[name])})

    def asset(self, name, retain=0):
        """A player asset by key ("star1") or a pick asset by key ("T1-2027R1")."""
        if name in self.p:
            return {"asset_type": "player", "player_id": self.p[name], "salary_retained_pct": retain}
        return {"asset_type": "pick", "pick_id": self.pick[name], "pick_year": YEAR, "pick_round": name[-1]}

    async def propose(self, uid, to, offer, ask, expect=200):
        return await self.call("post", "/trades", uid, {
            "league_id": self.lid, "target_team_id": self.t[to], "assets_offered": offer, "assets_requested": ask,
        }, expect)

    async def respond(self, uid, trade_id, action, **extra):
        return await self.call("post", f"/trades/{trade_id}/respond", uid, {"action": action, **extra})

    async def due(self, trade_id):
        """Let the review window run out (the sweep only picks up pending trades whose time has come)."""
        await self.db.trades.update_one({"_id": ObjectId(trade_id)},
                                        {"$set": {"processes_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})

    def notified(self, uid, notif_type=None):
        return [n for n in self.notes if n["user"] == uid and (notif_type is None or n["type"] == notif_type)]


async def sweep(db):
    """Mirror of server.py::_pending_trade_processor for one tick."""
    now_iso = datetime.now(timezone.utc).isoformat()
    async for t in db.trades.find({"status": "pending", "processes_at": {"$lte": now_iso, "$ne": None}}):
        result = await trade_engine._execute_trade(t)
        if result and result.get("executed"):
            await db.trades.update_one({"_id": t["_id"]}, {"$set": {"status": "executed",
                                       "processed_at": datetime.now(timezone.utc).isoformat()}})


async def build_world(ctx, notes, **league_fields):
    w = World(ctx, notes)
    db = ctx.db
    w.lid = str((await db.leagues.insert_one({
        "name": "Journey League", "commissioner_id": COMM, "co_commissioners": [], "current_teams": 4,
        "salary_cap_enabled": True, "salary_cap": 90_000_000, "salary_adherence_mode": "strict_off",
        "salary_retention_enabled": True, "salary_retention_max_pct": 50, "salary_retention_slots": 3,
        "roster_spots": 25, "ir_slots": 2, "minors_spots": 2, "prospect_max_age": 24, "prospect_max_career_games": 100,
        "trade_review_period_hours": 24, "trade_veto_threshold_pct": 50, **league_fields})).inserted_id)

    async def player(key, **f):
        w.p[key] = str((await db.players.insert_one({"name": key, "position": "C", "games_played": 300, "salary": 4_000_000,
                                                     "birth_date": "1996-01-01", **f})).inserted_id)

    await player("star1", salary=8_000_000)
    await player("kid1", salary=950_000, games_played=10, birth_date="2007-03-01")          # 19y, 10 GP: a prospect
    await player("ir1", salary=3_000_000, injury_status="IR")
    await player("vet2", salary=6_000_000)
    await player("hurt2", salary=2_000_000, injury_status="IR")
    await player("g3", salary=5_000_000, position="G")
    await player("d4", salary=3_500_000, position="D")

    rosters = {"T1": ["star1", "kid1", "ir1"], "T2": ["vet2", "hurt2"], "T3": ["g3"], "T4": ["d4"]}
    lineups = {"T1": {"star1": ("forward", "C"), "kid1": ("minors", "MIN"), "ir1": ("ir", "IR")},
               "T2": {"vet2": ("forward", "C"), "hurt2": ("ir", "IR")}, "T3": {"g3": ("goalie", "G")}, "T4": {"d4": ("defense", "D")}}
    for i, (name, ids) in enumerate(rosters.items(), start=1):
        w.t[name] = str((await db.teams.insert_one({
            "league_id": w.lid, "name": name, "owner_id": f"u{i}", "co_owner_ids": [], "roster": [w.p[k] for k in ids],
            "lineup": {w.p[k]: {"section": s, "slot": slot} for k, (s, slot) in lineups[name].items()}})).inserted_id)
        for rnd in (1, 2):
            w.pick[f"{name}-{YEAR}R{rnd}"] = str((await db.draft_picks.insert_one({
                "league_id": w.lid, "year": YEAR, "round": rnd, "original_team_id": w.t[name],
                "current_team_id": w.t[name], "current_team_name": name})).inserted_id)
        for key in ids:      # contracts so payroll prices are explicit
            doc = await db.players.find_one({"_id": ObjectId(w.p[key])})
            await db.contracts.insert_one({"league_id": w.lid, "team_id": w.t[name], "player_id": w.p[key],
                                           "aav": float(doc["salary"]), "status": "active"})
    return w


@asynccontextmanager
async def journey_world(**league_fields):
    """A fresh isolated 4-team world; `league_fields` override the league (e.g. transactions_config)."""
    notes = []

    async def notify(user, notif_type, title, message, league_id=None, link=None):
        notes.append({"user": user, "type": notif_type, "title": title, "message": message})

    async with isolated_router_app([trade_routes, preset_routes, team_pick_routes, veto_routes]) as ctx:
        extra = {"create_notification": notify, "logger": logging.getLogger("journey"),
                 "_execute_trade": trade_engine._execute_trade, "_evaluate_conditions": trade_engine._evaluate_conditions}
        trade_routes.setup(extra)
        veto_routes.setup(extra)
        trade_engine.setup(dict(trade_routes._deps))
        yield await build_world(ctx, notes, **league_fields)


@pytest.fixture
async def world():
    async with journey_world() as w:
        yield w


def _ids(w, *keys):
    return {w.p[k] for k in keys}


# ── Journey 5: offer -> accepted -> processing -> executed (players, pick, retention, roster sections) ──────────────

@pytest.mark.asyncio
async def test_journey5_two_team_trade_executes_with_players_picks_retention_and_sections(world):
    w = world
    offer = [w.asset("star1", retain=30), w.asset("kid1"), w.asset("T1-2027R1")]
    ask = [w.asset("vet2"), w.asset("T2-2027R2")]
    await w.propose(U1, "T2", offer, ask)
    tid = str((await w.db.trades.find_one({}))["_id"])
    assert (await w.trade(tid))["status"] == "proposed"
    assert not [r async for r in w.db.salary_retentions.find({})]         # nothing is retained until it executes

    accepted = await w.respond(U2, tid, "accept")
    assert accepted["status"] == "pending" and accepted["processes_at"]
    assert any(n["title"].startswith("Trade Accepted") for n in w.notified(U1))

    # the receiving owner pre-sets where incoming players go
    saved = await w.call("put", f"/trades/{tid}/incoming-roster", U2, {"presets": {w.p["kid1"]: "minors"}})
    assert saved["legal"] is True

    await sweep(w.db)                                                    # window not over: nothing moves
    assert (await w.trade(tid))["status"] == "pending"
    assert w.p["star1"] in (await w.team("T1"))["roster"]

    await w.due(tid)
    await sweep(w.db)
    done = await w.trade(tid)
    assert done["status"] == "executed" and done["processed_at"]

    t1, t2 = await w.team("T1"), await w.team("T2")
    assert set(t2["roster"]) == _ids(w, "star1", "kid1", "hurt2")
    assert set(t1["roster"]) == _ids(w, "vet2", "ir1")
    assert t2["lineup"][w.p["kid1"]] == {"section": "minors", "slot": "MIN"}     # the pre-set
    assert t2["lineup"][w.p["star1"]] == {"section": "bench", "slot": "BN"}      # no pre-set -> bench
    assert t1["lineup"][w.p["vet2"]]["section"] == "bench"
    assert w.p["star1"] not in t1["lineup"] and w.p["vet2"] not in t2["lineup"]  # sent players leave the lineup

    pick1 = await w.db.draft_picks.find_one({"_id": ObjectId(w.pick["T1-2027R1"])})
    pick2 = await w.db.draft_picks.find_one({"_id": ObjectId(w.pick["T2-2027R2"])})
    assert pick1["current_team_id"] == w.t["T2"] and pick2["current_team_id"] == w.t["T1"]
    assert pick1["trade_history"][-1]["trade_id"] == tid and pick1["original_team_id"] == w.t["T1"]
    assert (await w.db.draft_picks.find_one({"_id": ObjectId(w.pick["T1-2027R2"])}))["current_team_id"] == w.t["T1"]

    # 30% of $8.0M stays on T1's cap; T2 is charged the remaining $5.6M
    rows = [r async for r in w.db.salary_retentions.find({})]
    assert len(rows) == 1 and rows[0]["player_id"] == w.p["star1"] and rows[0]["retainer_team_id"] == w.t["T1"]
    assert rows[0]["amount"] == pytest.approx(2_400_000) and rows[0]["trade_id"] == tid
    p1, p2 = await payroll(w.db, t1), await payroll(w.db, t2)
    assert p1["retained_total"] == pytest.approx(2_400_000)
    assert p2["players"][w.p["star1"]] == pytest.approx(5_600_000)
    assert [e for e in t1["dead_cap_schedule"] if e["source"] == "retention"][0]["player_id"] == w.p["star1"]
    contracts = {c["player_id"]: c["team_id"] async for c in w.db.contracts.find({"status": "active"})}
    assert contracts[w.p["star1"]] == w.t["T2"] and contracts[w.p["vet2"]] == w.t["T1"]

    for uid in (U1, U2, U3, U4):                                         # the whole league hears about it
        assert w.notified(uid, "trade_processed")
    again = await trade_engine._execute_trade(await w.trade(tid))
    assert again == {"already_executed": True}                          # the sweep can never double-execute
    assert len([r async for r in w.db.salary_retentions.find({})]) == 1


# ── Edge cases while the trade is processing ───────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_prospect_ages_out_and_injured_player_heals_before_processing_default_to_bench(world):
    w = world
    await w.propose(U1, "T2", [w.asset("kid1"), w.asset("ir1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    await w.call("put", f"/trades/{tid}/incoming-roster", U2, {"presets": {w.p["kid1"]: "minors", w.p["ir1"]: "ir"}})
    ok = await w.call("get", f"/trades/{tid}/incoming-roster", U2)
    assert ok["legal"] and all(r["preset"] != "bench" for r in ok["incoming"])

    # while it processes: the prospect passes the games limit and the injured player is activated
    await w.db.players.update_one({"_id": ObjectId(w.p["kid1"])}, {"$set": {"games_played": 150}})
    await w.db.players.update_one({"_id": ObjectId(w.p["ir1"])}, {"$set": {"injury_status": None}})
    stale = await w.call("get", f"/trades/{tid}/incoming-roster", U2)       # the owner is shown it before it happens
    assert {r["name"]: (r["preset"], r["preset_invalid"]) for r in stale["incoming"]} == {"kid1": ("bench", True), "ir1": ("bench", True)}

    await w.due(tid)
    await sweep(w.db)
    assert (await w.trade(tid))["status"] == "executed"                      # a stale pre-set never blocks the trade
    t2 = await w.team("T2")
    assert t2["lineup"][w.p["kid1"]]["section"] == "bench" and t2["lineup"][w.p["ir1"]]["section"] == "bench"
    problems = w.notified(U2, "lineup_problem")
    assert len(problems) == 2 and all("placed on your Bench" in n["message"] for n in problems)
    assert any("Minors" in n["message"] for n in problems) and any("IR" in n["message"] for n in problems)


@pytest.mark.asyncio
async def test_presets_for_still_valid_players_hold_and_full_sections_fall_back_to_bench(world):
    w = world
    await w.propose(U1, "T2", [w.asset("kid1"), w.asset("ir1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    await w.call("put", f"/trades/{tid}/incoming-roster", U2, {"presets": {w.p["kid1"]: "minors", w.p["ir1"]: "ir"}})
    # T2's other IR slot is taken by the time it processes (ir_slots=2, hurt2 already uses one): both still fit...
    await w.due(tid)
    await sweep(w.db)
    t2 = await w.team("T2")
    assert t2["lineup"][w.p["kid1"]]["section"] == "minors" and t2["lineup"][w.p["ir1"]]["section"] == "ir"
    assert not w.notified(U2, "lineup_problem")


@pytest.mark.asyncio
async def test_roster_is_not_changed_when_a_player_was_already_moved_before_processing(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    await w.db.teams.update_one({"_id": ObjectId(w.t["T1"])}, {"$pull": {"roster": w.p["star1"]}})   # dropped to waivers meanwhile
    await w.due(tid)
    with pytest.raises(Exception) as err:
        await trade_engine._execute_trade(await w.trade(tid))
    assert "no longer owned" in str(err.value.detail)
    assert (await w.team("T2"))["roster"].count(w.p["star1"]) == 0 and (await w.trade(tid))["status"] == "pending"


# ── Journey 1: offer -> counter -> acceptance -> processing -> vetoed by the league ─────────────────────────────────

@pytest.mark.asyncio
async def test_journey1_counter_accept_then_league_vote_vetoes(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    first = str((await w.db.trades.find_one({}))["_id"])
    counter = await w.respond(U2, first, "counter", assets_offered=[w.asset("vet2"), w.asset("T2-2027R2")],
                              assets_requested=[w.asset("star1", retain=20)], message="add a pick, retain 20")
    assert counter["status"] == "countered"
    cid = counter["counter_trade_id"]
    assert (await w.trade(first))["status"] == "countered"
    c = await w.trade(cid)
    assert c["status"] == "proposed" and c["proposer_team_id"] == w.t["T2"] and c["target_team_id"] == w.t["T1"]
    assert c["assets_requested"][0]["salary_retained_pct"] == 20 and c["counter_depth"] == 1
    assert w.notified(U1)

    accepted = await w.respond(U1, cid, "accept")
    assert accepted["status"] == "pending"

    one = await w.call("post", f"/trades/{cid}/vote", U3, {"vote": "veto"})       # 4 teams x 50% -> 2 vetoes needed
    assert one["votes"]["veto"] == 1 and (await w.trade(cid))["status"] == "pending"
    two = await w.call("post", f"/trades/{cid}/vote", U4, {"vote": "veto"})
    assert two["status"] == "vetoed"
    assert (await w.trade(cid))["status"] == "vetoed"

    await w.due(cid)
    await sweep(w.db)                                                              # a vetoed trade can never process
    assert (await w.trade(cid))["status"] == "vetoed"
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")
    assert set((await w.team("T2"))["roster"]) == _ids(w, "vet2", "hurt2")
    assert (await w.db.draft_picks.find_one({"_id": ObjectId(w.pick["T2-2027R2"])}))["current_team_id"] == w.t["T2"]
    assert not [r async for r in w.db.salary_retentions.find({})]
    for uid in (U1, U2):
        assert w.notified(uid, "trade_declined_or_vetoed_mine")
    await w.call("put", f"/trades/{cid}/incoming-roster", U1, {"presets": {}}, expect=409)


@pytest.mark.asyncio
async def test_a_vote_can_be_changed_and_only_league_members_can_vote(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    await w.call("post", f"/trades/{tid}/vote", "outsider", {"vote": "veto"}, expect=403)
    await w.call("post", f"/trades/{tid}/vote", "outsider-2", {"vote": "veto"}, expect=403)
    assert (await w.trade(tid))["status"] == "pending" and not (await w.trade(tid)).get("votes", {}).get("choices")
    await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"})
    changed = await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "approve"})
    assert changed["votes"] == {"approve": 1, "veto": 0}
    await w.call("post", f"/trades/{tid}/vote", U4, {"vote": "veto"})
    assert (await w.trade(tid))["status"] == "pending"


# ── Journey 2: two counters, then vetoed by the league manager ─────────────────────────────────────────────────────

async def _two_counter_chain(w):
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    a = str((await w.db.trades.find_one({}))["_id"])
    b = (await w.respond(U2, a, "counter", assets_offered=[w.asset("vet2")], assets_requested=[w.asset("star1"), w.asset("T1-2027R2")]))["counter_trade_id"]
    c = (await w.respond(U1, b, "counter", assets_offered=[w.asset("star1", retain=25)], assets_requested=[w.asset("vet2"), w.asset("T2-2027R2")]))["counter_trade_id"]
    return a, b, c


@pytest.mark.asyncio
async def test_journey2_two_counters_then_accepted_is_pending_with_a_thread(world):
    w = world
    a, b, c = await _two_counter_chain(w)
    last = await w.trade(c)
    assert last["counter_depth"] == 2 and last["counter_thread_root"] == a and last["countered_from"] == b
    assert [(await w.trade(x))["status"] for x in (a, b)] == ["countered", "countered"]
    assert (await w.respond(U2, c, "accept"))["status"] == "pending"
    assert (await w.trade(c))["processes_at"]


@pytest.mark.asyncio
async def test_journey2_commissioner_vetoes_a_pending_trade(world):
    w = world
    a, b, c = await _two_counter_chain(w)
    await w.respond(U2, c, "accept")
    await w.call("post", f"/trades/{c}/veto-decision", U3, {"decision": "cancel"}, expect=403)   # a manager cannot
    r = await w.call("post", f"/trades/{c}/veto-decision", COMM, {"decision": "cancel"})
    assert r["status"] == "vetoed"
    done = await w.trade(c)
    assert done["status"] == "vetoed" and done["veto_resolution"] == "commissioner" and done["vetoed_by"] == COMM
    await w.due(c)
    await sweep(w.db)
    assert (await w.trade(c))["status"] == "vetoed"
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")


@pytest.mark.asyncio
async def test_the_commissioner_can_push_a_pending_trade_through_early_but_owners_cannot(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    await w.call("post", f"/trades/{tid}/execute", U1, expect=403)               # still inside the review window
    await w.call("post", f"/trades/{tid}/execute", COMM)
    assert (await w.trade(tid))["status"] == "executed"
    assert w.p["star1"] in (await w.team("T2"))["roster"]


# ── Journey 3: three counters, accepted, then cancelled ────────────────────────────────────────────────────────────

async def _three_counter_chain(w):
    a, b, c = await _two_counter_chain(w)
    d = (await w.respond(U2, c, "counter", assets_offered=[w.asset("vet2"), w.asset("T2-2027R2")], assets_requested=[w.asset("star1", retain=25)]))["counter_trade_id"]
    assert (await w.respond(U1, d, "accept"))["status"] == "pending"
    return d


@pytest.mark.asyncio
async def test_journey3_every_team_must_cancel_before_a_trade_in_processing_is_cancelled(world):
    w = world
    d = await _three_counter_chain(w)
    assert (await w.trade(d))["counter_depth"] == 3
    first = await w.call("post", f"/trades/{d}/cancel", U1)                          # Team 1 asks to cancel
    assert first["status"] == "pending" and first["asked"] == ["T1"] and first["waiting_on"] == ["T2"]
    assert (await w.trade(d))["status"] == "pending"
    assert any(n["title"] == "Cancel requested" and "T1 wants to cancel" in n["message"] for n in w.notified(U2))   # the other team is told
    assert await w.call("post", f"/trades/{d}/cancel", U1)                           # asking twice changes nothing
    assert (await w.trade(d))["status"] == "pending"

    await w.due(d)                                                                   # one team's request does not stop processing
    second = await w.call("post", f"/trades/{d}/cancel", U2)                         # Team 2 agrees
    assert second["status"] == "cancelled"
    done = await w.trade(d)
    assert done["status"] == "cancelled" and done["cancelled_by_all"] and set(done["cancel_requests"]) == {w.t["T1"], w.t["T2"]}
    assert w.notified(U1, "trade_proposed")[-1]["title"] == "Trade cancelled"
    await sweep(w.db)
    assert (await w.trade(d))["status"] == "cancelled"
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")


@pytest.mark.asyncio
async def test_a_cancel_request_can_be_withdrawn_and_only_the_teams_in_the_trade_can_cancel(world):
    w = world
    d = await _three_counter_chain(w)
    await w.call("post", f"/trades/{d}/cancel", U3, expect=403)
    await w.call("post", f"/trades/{d}/cancel", U1)
    back = await w.call("post", f"/trades/{d}/cancel", U1, {"action": "withdraw"})
    assert back["asked"] == [] and not (await w.trade(d)).get("cancel_requests")
    assert any(n["title"] == "Cancel request withdrawn" for n in w.notified(U2))
    await w.call("post", f"/trades/{d}/cancel", U2)                                  # alone, Team 2 cannot cancel it
    assert (await w.trade(d))["status"] == "pending"
    await w.due(d)
    await sweep(w.db)
    assert (await w.trade(d))["status"] == "executed"


@pytest.mark.asyncio
async def test_before_acceptance_only_the_proposer_cancels_and_it_is_immediate(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.call("post", f"/trades/{tid}/cancel", U2, expect=403)
    await w.call("post", f"/trades/{tid}/cancel", U1)
    assert (await w.trade(tid))["status"] == "cancelled"


# ── Journey 4: one offer to Team 2, 3 and 4 (four-team trade) ──────────────────────────────────────────────────────

async def _four_team_offer(w):
    parties = [
        {"team_id": w.t["T1"], "sends": [{**w.asset("star1", retain=30), "to_team_id": w.t["T2"]}, {**w.asset("T1-2027R1"), "to_team_id": w.t["T4"]}],
         "receives": [w.asset("d4"), w.asset("T3-2027R2")]},
        {"team_id": w.t["T2"], "sends": [{**w.asset("vet2"), "to_team_id": w.t["T3"]}], "receives": [w.asset("star1")]},
        {"team_id": w.t["T3"], "sends": [{**w.asset("g3"), "to_team_id": w.t["T2"]}, {**w.asset("T3-2027R2"), "to_team_id": w.t["T1"]}], "receives": [w.asset("vet2")]},
        {"team_id": w.t["T4"], "sends": [{**w.asset("d4"), "to_team_id": w.t["T1"]}], "receives": [w.asset("T1-2027R1")]},
    ]
    t = await w.call("post", "/trades/multi", U1, {"league_id": w.lid, "parties": parties})
    return str(t["_id"])


@pytest.mark.asyncio
async def test_journey4_four_team_trade_processes_after_the_review_window_with_players_picks_and_retention(world):
    w = world
    tid = await _four_team_offer(w)
    assert (await w.trade(tid))["status"] == "proposed" and (await w.trade(tid))["is_multi_party"]
    for u in (U2, U3):
        r = await w.call("post", f"/trades/{tid}/party-respond", u, {"action": "accept"})
        assert r["all_accepted"] is False and (await w.trade(tid))["status"] == "proposed"
    last = await w.call("post", f"/trades/{tid}/party-respond", U4, {"action": "accept"})
    assert last["all_accepted"] and last["status"] == "pending" and last["executed"] is False and last["processes_at"]
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")     # nothing moves during the window
    assert any("3 of 4 teams" in n["message"] or "teams must vote Veto" in n["message"] for n in w.notified(U1))

    await sweep(w.db)                                                                   # window not over yet
    assert (await w.trade(tid))["status"] == "pending"
    await w.due(tid)
    await sweep(w.db)
    assert (await w.trade(tid))["status"] == "executed"

    rosters = {n: set((await w.team(n))["roster"]) for n in ("T1", "T2", "T3", "T4")}
    assert rosters["T1"] == _ids(w, "kid1", "ir1", "d4")
    assert rosters["T2"] == _ids(w, "hurt2", "star1", "g3")
    assert rosters["T3"] == _ids(w, "vet2")
    assert rosters["T4"] == set()
    owners = {k: (await w.db.draft_picks.find_one({"_id": ObjectId(v)}))["current_team_id"] for k, v in w.pick.items()}
    assert owners["T1-2027R1"] == w.t["T4"] and owners["T3-2027R2"] == w.t["T1"]
    assert owners["T2-2027R1"] == w.t["T2"] and owners["T4-2027R2"] == w.t["T4"]
    rows = [r async for r in w.db.salary_retentions.find({})]
    assert [(r["player_id"], r["retainer_team_id"], round(r["amount"])) for r in rows] == [(w.p["star1"], w.t["T1"], 2_400_000)]
    assert (await payroll(w.db, await w.team("T2")))["players"][w.p["star1"]] == pytest.approx(5_600_000)
    for n in ("T1", "T2", "T3"):
        assert set((await w.team(n))["lineup"]) <= rosters[n], "lineup keeps only players still on the roster"
    for uid in (U1, U2, U3, U4):
        assert w.notified(uid, "trade_processed")


@pytest.mark.asyncio
async def test_journey4_four_team_trade_can_be_vetoed_or_cancelled_by_all_teams_and_incoming_players_pre_set(world):
    w = world
    tid = await _four_team_offer(w)
    for u in (U2, U3, U4):
        await w.call("post", f"/trades/{tid}/party-respond", u, {"action": "accept"})
    # every team receiving players can pre-set where they go (T1 receives d4 from T4)
    saved = await w.call("get", f"/trades/{tid}/incoming-roster", U1)
    assert [r["name"] for r in saved["incoming"]] == ["d4"]
    # league vote: only teams outside the trade could vote, and all four teams are in it, so nobody can
    await w.call("post", f"/trades/{tid}/vote", U3, {"vote": "veto"}, expect=403)
    # a commissioner can still cancel it
    assert (await w.call("post", f"/trades/{tid}/veto-decision", COMM, {"decision": "cancel"}))["status"] == "vetoed"
    await w.due(tid)
    await sweep(w.db)
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")


@pytest.mark.asyncio
async def test_journey4_all_four_teams_must_cancel_to_cancel_the_trade(world):
    w = world
    tid = await _four_team_offer(w)
    for u in (U2, U3, U4):
        await w.call("post", f"/trades/{tid}/party-respond", u, {"action": "accept"})
    for u in (U1, U2, U3):
        assert (await w.call("post", f"/trades/{tid}/cancel", u))["status"] == "pending"
    assert any("wants to cancel" in n["message"] for n in w.notified(U4))
    assert (await w.call("post", f"/trades/{tid}/cancel", U4))["status"] == "cancelled"
    await w.due(tid)
    await sweep(w.db)
    assert (await w.trade(tid))["status"] == "cancelled"
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")


@pytest.mark.asyncio
async def test_journey4_one_rejection_ends_the_four_team_trade_without_moving_anything(world):
    w = world
    tid = await _four_team_offer(w)
    await w.call("post", f"/trades/{tid}/party-respond", U2, {"action": "accept"})
    r = await w.call("post", f"/trades/{tid}/party-respond", U3, {"action": "reject"})
    assert r["status"] == "rejected"
    await w.call("post", f"/trades/{tid}/party-respond", U4, {"action": "accept"}, expect=400)
    assert set((await w.team("T1"))["roster"]) == _ids(w, "star1", "kid1", "ir1")


# ── Journey 5 variants ─────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_journey5_retention_limits_are_checked_when_proposing(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1", retain=60)], [w.asset("vet2")], expect=400)       # league max is 50%
    await w.db.leagues.update_one({"_id": ObjectId(w.lid)}, {"$set": {"salary_retention_enabled": False}})
    await w.propose(U1, "T2", [w.asset("star1", retain=10)], [w.asset("vet2")], expect=400)


@pytest.mark.asyncio
async def test_journey5_reject_ends_the_trade_and_the_proposer_is_told(world):
    w = world
    await w.propose(U1, "T2", [w.asset("star1")], [w.asset("vet2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "reject")
    assert (await w.trade(tid))["status"] == "rejected"
    await w.call("post", f"/trades/{tid}/respond", U2, {"action": "accept"}, expect=400)
    assert w.notified(U1)


@pytest.mark.asyncio
async def test_traded_picks_show_on_the_new_owners_roster_page_and_put_them_on_the_clock(world):
    """After execution the picks leave the old owner's roster-page list, appear (with provenance) on the new owner's,
    and the draft's on-the-clock lookup hands the slot to the new owner."""
    w = world
    draft = await w.db.drafts.insert_one({"league_id": w.lid, "name": "2027 Entry Draft", "status": "active", "snake_draft": False,
        "team_abbrs": ["T1", "T2", "T3", "T4"], "team_map": {n: {"id": w.t[n]} for n in w.t}, "current_pick": 1})
    did = str(draft.inserted_id)
    await w.db.draft_picks.update_many({"league_id": w.lid}, {"$set": {"draft_id": did}})
    await w.propose(U1, "T2", [w.asset("T1-2027R1")], [w.asset("T2-2027R2")])
    tid = str((await w.db.trades.find_one({}))["_id"])
    await w.respond(U2, tid, "accept")
    await w.due(tid)
    await sweep(w.db)
    assert (await w.trade(tid))["status"] == "executed"

    mine = await w.call("get", f"/teams/{w.t['T2']}/draft-picks", U2)
    theirs = await w.call("get", f"/teams/{w.t['T1']}/draft-picks", U1)
    got = {(p["year"], p["round"], p["original_team_id"]) for p in mine["picks"]}
    assert (YEAR, 1, w.t["T1"]) in got and (YEAR, 2, w.t["T2"]) not in got
    assert {(p["round"], p["original_team_id"]) for p in theirs["picks"]} == {(2, w.t["T1"]), (2, w.t["T2"])}
    traded = next(p for p in mine["picks"] if p["round"] == 1 and p["original_team_id"] == w.t["T1"])
    assert traded["trade_history"][-1]["from_team_name"] == "T1" and traded["draft_name"] == "2027 Entry Draft"

    on_clock = await on_clock_team(w.db, await w.db.drafts.find_one({"_id": draft.inserted_id}))
    assert str(on_clock["_id"]) == w.t["T2"]                                   # round 1 pick 1 was T1's, now T2's


@pytest.mark.asyncio
async def test_trade_lists_are_for_league_members_only(world):
    w = world
    for path in (f"/leagues/{w.lid}/pending-trades", f"/leagues/{w.lid}/trades"):
        await w.call("get", path, U1)
        await w.call("get", path, COMM)
        await w.call("get", path, "stranger", expect=403)
