"""The waiver engine: claim priority, FAAB bids, position limits, the salary cap, one win per team and failed finalisations.

These run the engine directly against a scratch database, so every rule can be set up exactly."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from services import waiver_engine
from services.waiver_engine import _build_priority_order, compute_next_run, process_pending_claims

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def run(scenario):
    """Run `scenario(db)` on a scratch database that is dropped afterwards."""
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"waiver_rules_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def league(db, system="faab", **fields):
    doc = {"name": "L", "transactions_config": {"waiver": {"system_type": system, **fields.pop("waiver", {})}, **fields.pop("config", {})}, **fields}
    return str((await db.leagues.insert_one(doc)).inserted_id)


async def team(db, league_id, name, roster=(), wins=0, points_for=0, **fields):
    doc = {"league_id": league_id, "name": name, "roster": list(roster), "wins": wins, "points_for": points_for, **fields}
    return str((await db.teams.insert_one(doc)).inserted_id)


async def player(db, name="Target", position="C", **fields):
    fields.setdefault("salary", 1_000_000)   # an explicit salary, so no scoring service is needed to price the player
    return str((await db.players.insert_one({"name": name, "position": position, **fields})).inserted_id)


async def claim(db, league_id, team_id, team_name, player_id, bid=0, created="2026-11-19T10:00:00+00:00", **fields):
    doc = {"league_id": league_id, "team_id": team_id, "team_name": team_name, "player_id": player_id, "player_name": "Target",
           "bid_amount": bid, "status": "pending", "created_at": created, **fields}
    return (await db.waiver_claims.insert_one(doc)).inserted_id


async def status(db, claim_id):
    return await db.waiver_claims.find_one({"_id": claim_id})


# ---------------------------------------------------------------- priority order

def test_priority_order_follows_the_leagues_setting():
    async def scenario(db):
        lid = await league(db, "auto_priority")
        best, middle, worst = await team(db, lid, "best", wins=9), await team(db, lid, "middle", wins=5, points_for=300), await team(db, lid, "worst", wins=1)
        tied_lower = await team(db, lid, "tied-lower-points", wins=5, points_for=100)
        doc = await db.leagues.find_one({"_id": ObjectId(lid)})
        assert await _build_priority_order(db, doc) == [worst, tied_lower, middle, best], "worst record first, points break ties"

        doc["transactions_config"]["waiver"].update(priority_order="manual", manual_priority_order=[middle, "not-in-league", best])
        order = await _build_priority_order(db, doc)
        assert order[:2] == [middle, best] and set(order) == {best, middle, worst, tied_lower}, "teams missing from the list go last, strangers are ignored"

        doc["transactions_config"]["waiver"]["priority_order"] = "random"
        assert set(await _build_priority_order(db, doc)) == {best, middle, worst, tied_lower}
        return await _build_priority_order(db, {"_id": ObjectId(), "transactions_config": {}})
    assert run(scenario) == []


# ---------------------------------------------------------------- one pass

def test_a_league_that_does_not_exist_or_has_nothing_due_processes_nothing():
    async def scenario(db):
        assert (await process_pending_claims(db, str(ObjectId())))["error"] == "league_not_found"
        lid = await league(db)
        t, p = await team(db, lid, "T"), await player(db)
        later = (NOW + timedelta(hours=5)).isoformat()
        await claim(db, lid, t, "T", p, processes_at=later)
        assert await process_pending_claims(db, lid, now=NOW) == {"processed": 0, "results": [], "skipped": 1}
    run(scenario)


def test_the_highest_bid_wins_pays_and_drops_the_player_it_named():
    async def scenario(db):
        lid = await league(db, "faab")
        keep, drop = await player(db, "Keeper"), await player(db, "Dropped")
        target = await player(db)
        rich, poor = await team(db, lid, "Rich", roster=[keep, drop]), await team(db, lid, "Poor")
        await db.waiver_budgets.insert_many([{"league_id": lid, "team_id": rich, "spent": 0, "remaining": 100},
                                             {"league_id": lid, "team_id": poor, "spent": 0, "remaining": 100}])
        high = await claim(db, lid, rich, "Rich", target, bid=30, drop_player_id=drop, drop_player_name="Dropped")
        low = await claim(db, lid, poor, "Poor", target, bid=10)
        logged, told, broadcasts = [], [], []

        async def log_activity(league_id, kind, message, user, metadata=None):
            logged.append((kind, message))

        async def create_notification(user, kind, title, message, league_id, link):
            told.append((user, title, message))

        async def broadcast(room, event, payload):
            broadcasts.append(event)

        await db.teams.update_one({"_id": ObjectId(rich)}, {"$set": {"owner_id": "u-rich", "co_owner_ids": ["u-co"]}})
        result = await process_pending_claims(db, lid, now=NOW, log_activity=log_activity, create_notification=create_notification, broadcast=broadcast)

        assert result["processed"] == 1 and result["results"][0]["winner"] == "Rich" and result["results"][0]["losers"] == ["Poor"]
        assert (await status(db, high))["status"] == "won" and (await status(db, low))["status"] == "lost"
        assert sorted((await db.teams.find_one({"_id": ObjectId(rich)}))["roster"]) == sorted([keep, target])
        assert (await db.waiver_budgets.find_one({"team_id": rich}))["remaining"] == 70
        assert (await db.waiver_budgets.find_one({"team_id": poor}))["remaining"] == 100, "only the winner pays"
        assert [kind for kind, _ in logged] == ["waiver_lost", "waiver_won"] and "won by Rich" in logged[0][1]
        assert sorted(u for u, _, _ in told) == ["u-co", "u-rich"] and "bid $30" in told[0][2]
        assert broadcasts == ["waivers_processed"]
        assert (await db.leagues.find_one({"_id": ObjectId(lid)}))["waivers_last_processed_at"] == NOW.isoformat()
    run(scenario)


def test_with_equal_bids_the_earlier_claim_wins_and_with_auto_priority_the_better_priority_wins():
    async def scenario(db):
        lid = await league(db, "faab")
        a, b, target = await team(db, lid, "A"), await team(db, lid, "B"), await player(db)
        late = await claim(db, lid, a, "A", target, bid=5, created="2026-11-19T12:00:00+00:00")
        early = await claim(db, lid, b, "B", target, bid=5, created="2026-11-19T09:00:00+00:00")
        await process_pending_claims(db, lid, now=NOW)
        assert (await status(db, early))["status"] == "won" and (await status(db, late))["status"] == "lost"

        lid = await league(db, "auto_priority")
        strong, weak = await team(db, lid, "Strong", wins=9), await team(db, lid, "Weak", wins=1)
        target = await player(db)
        strong_claim = await claim(db, lid, strong, "Strong", target, created="2026-11-19T08:00:00+00:00")
        weak_claim = await claim(db, lid, weak, "Weak", target, created="2026-11-19T11:00:00+00:00")
        result = await process_pending_claims(db, lid, now=NOW)
        assert result["system_type"] == "auto_priority" and (await status(db, weak_claim))["status"] == "won"
        assert (await status(db, strong_claim))["status"] == "lost", "the worst team picks first"
    run(scenario)


def test_a_team_that_wins_one_player_waits_for_the_next_pass_for_its_other_claims():
    async def scenario(db):
        lid = await league(db, "faab")
        greedy, other = await team(db, lid, "Greedy"), await team(db, lid, "Other")
        first, second = await player(db, "First"), await player(db, "Second")
        won = await claim(db, lid, greedy, "Greedy", first, bid=9)
        deferred = await claim(db, lid, greedy, "Greedy", second, bid=8)
        other_claim = await claim(db, lid, other, "Other", second, bid=1)
        result = await process_pending_claims(db, lid, now=NOW)
        assert [r["player_id"] for r in result["results"]] == [first, second]
        assert (await status(db, won))["status"] == "won"
        assert (await status(db, deferred)).get("deferred_at") == NOW.isoformat() and (await status(db, deferred))["status"] == "pending"
        assert (await status(db, other_claim))["status"] == "won", "the next team takes the player the first one had to wait on"
    run(scenario)


def test_a_claim_that_breaks_a_position_limit_is_denied_and_the_next_team_gets_the_player():
    async def scenario(db):
        lid = await league(db, "faab", enforce_position_maxes=True, position_breakdown={"active": {"G": 1}})
        goalie_on_roster = await player(db, "Starter", "G")
        target = await player(db, "New goalie", "G")
        blocked, free = await team(db, lid, "Blocked", roster=[goalie_on_roster]), await team(db, lid, "Free")
        blocked_claim = await claim(db, lid, blocked, "Blocked", target, bid=50)
        free_claim = await claim(db, lid, free, "Free", target, bid=1)
        await process_pending_claims(db, lid, now=NOW)
        denied = await status(db, blocked_claim)
        assert denied["status"] == "denied" and "G" in denied["denied_reason"]
        assert (await status(db, free_claim))["status"] == "won"
    run(scenario)


def test_a_claim_that_would_break_the_salary_cap_is_denied_and_nobody_wins_if_all_do():
    async def scenario(db):
        lid = await league(db, "faab", salary_cap_enabled=True, salary_cap=1_000_000)
        target = await player(db, contract={"aav": 4_000_000, "salary": 4_000_000, "yearsRemaining": 2}, salary=4_000_000, cap_hit=4_000_000)
        one, two = await team(db, lid, "One"), await team(db, lid, "Two")
        c1, c2 = await claim(db, lid, one, "One", target, bid=3), await claim(db, lid, two, "Two", target, bid=2)
        result = await process_pending_claims(db, lid, now=NOW)
        assert result["processed"] == 0
        assert (await status(db, c1))["denied_reason"] == "salary_cap_breach" and (await status(db, c2))["denied_reason"] == "salary_cap_breach"
        assert not (await db.teams.find_one({"_id": ObjectId(one)}))["roster"]
    run(scenario)


def test_claims_whose_team_has_disappeared_are_left_alone_and_no_legal_claimant_denies_the_rest(monkeypatch):
    async def scenario(db):
        lid = await league(db, "faab")
        target = await player(db)
        ghost = await claim(db, lid, str(ObjectId()), "Ghost", target, bid=4)
        result = await process_pending_claims(db, lid, now=NOW)
        assert result["processed"] == 0
        assert (await status(db, ghost))["status"] == "denied" and (await status(db, ghost))["denied_reason"] == "no_legal_claimant"
    run(scenario)


# ---------------------------------------------------------------- when finalising fails

def test_a_failed_finalisation_leaves_the_claim_pending_and_is_recorded(monkeypatch):
    async def scenario(db):
        async def refuse(*args, **kwargs):
            return False
        monkeypatch.setattr(waiver_engine, "_finalize_winner", refuse)
        lid = await league(db)
        t, p = await team(db, lid, "T"), await player(db)
        c = await claim(db, lid, t, "T", p, bid=2)
        assert (await process_pending_claims(db, lid, now=NOW))["processed"] == 0
        assert (await status(db, c))["status"] == "pending"
        assert (await db.waiver_processing_errors.find_one({"claim_id": str(c)}))["reason"] == "winner_finalize_aborted"
    run(scenario)


class _Failing:
    """A collection whose first roster addition fails, as a database fault would."""
    def __init__(self, real):
        self.real, self.failed = real, False

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def update_one(self, flt, update, **kwargs):
        if "$addToSet" in update and not self.failed:
            self.failed = True
            raise RuntimeError("disk full")
        return await self.real.update_one(flt, update, **kwargs)


class _DB:
    """A standalone-server view of the scratch database whose roster writes fail."""
    client = None

    def __init__(self, real):
        self._real = real
        self.teams = _Failing(real.teams)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_when_the_roster_write_fails_the_claim_and_the_bid_are_put_back():
    async def scenario(db):
        lid = await league(db)
        keep, drop, target = await player(db, "K"), await player(db, "D"), await player(db)
        t = await team(db, lid, "T", roster=[keep, drop])
        await db.waiver_budgets.insert_one({"league_id": lid, "team_id": t, "spent": 0, "remaining": 50})
        c = await claim(db, lid, t, "T", target, bid=20, drop_player_id=drop)
        winner = await status(db, c)
        assert await waiver_engine._finalize_winner(_DB(db), lid, winner, "faab", NOW.isoformat()) is False
        assert (await status(db, c))["status"] == "pending" and "processed_at" not in await status(db, c)
        assert (await db.waiver_budgets.find_one({"team_id": t}))["remaining"] == 50
        assert sorted((await db.teams.find_one({"_id": ObjectId(t)}))["roster"]) == sorted([keep, drop]), "the dropped player is back"
    run(scenario)


# ---------------------------------------------------------------- the next run

def test_the_next_run_follows_the_schedule_the_commissioner_set():
    def league(**waiver):
        return {"timezone": "America/Toronto", "transactions_config": {"waiver": {"enabled": True, **waiver}}}

    assert compute_next_run(league(enabled=False), now=NOW) is None
    assert compute_next_run({}, now=NOW) is None
    # NOW is Friday 07:00 in Toronto, so Saturday 06:00 local (11:00 UTC) comes before Wednesday 03:00 local.
    schedule = [{"day_of_week": 2, "time": "03:00"}, {"day_of_week": 5, "time": "06:00"}, {"day_of_week": "x"}]
    assert compute_next_run(league(processing_mode="scheduled", processing_schedule=schedule), now=NOW) == "2026-11-21T11:00:00+00:00"
    assert compute_next_run(league(processing_mode="scheduled", processing_schedule=[schedule[0]]), now=NOW) == "2026-11-25T08:00:00+00:00"
    assert compute_next_run(league(processing_mode="scheduled", processing_schedule=[]), now=NOW) is None
    assert compute_next_run(league(processing_mode="scheduled", processing_schedule=[{"day_of_week": "x"}]), now=NOW) is None
    odd_zone = {**league(processing_mode="scheduled", processing_schedule=[{"day_of_week": 5, "time": "13:00"}]), "timezone": "Not/AZone"}
    assert compute_next_run(odd_zone, now=NOW) == "2026-11-21T13:00:00+00:00", "an unknown time zone is read as UTC"
    assert compute_next_run(league(processing_days_count=3), now=NOW) == "2026-11-23T12:00:00+00:00"
    assert compute_next_run(league(), now=NOW) == "2026-11-22T12:00:00+00:00", "two days by default"
