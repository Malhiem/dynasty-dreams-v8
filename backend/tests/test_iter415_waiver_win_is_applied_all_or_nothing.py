"""A waiver win changes the claim, the FAAB budget and the roster together; if one write fails, the earlier ones are undone."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from services.waiver_engine import _finalize_winner

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat()


class Proxy:
    """The real database, except for the pieces a test replaces."""

    def __init__(self, real, **replaced):
        self._real, self._replaced = real, replaced

    @property
    def client(self):
        return self._replaced.get("client", self._real.client)

    def __getattr__(self, name):
        return self._replaced.get(name) or getattr(self._real, name)


class FailingCollection:
    """A collection whose update_one fails for the updates `fails_on` picks out."""

    def __init__(self, real, fails_on):
        self._real, self._fails_on = real, fails_on

    async def update_one(self, flt, update, **kwargs):
        if self._fails_on(update):
            raise RuntimeError("write failed")
        return await self._real.update_one(flt, update, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


class NoTransactions:
    async def start_session(self):
        raise RuntimeError("kaboom: something else went wrong")


def world(scenario):
    """Run `scenario(db, ids)` against a throwaway database holding one team, one budget and one pending claim."""
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"scratch_iter415_{uuid.uuid4().hex[:8]}"]
        try:
            team_id, league_id = ObjectId(), str(ObjectId())
            await db.teams.insert_one({"_id": team_id, "league_id": league_id, "roster": ["drop-me", "keep-me"]})
            await db.waiver_budgets.insert_one({"team_id": str(team_id), "league_id": league_id, "spent": 0.0, "remaining": 50.0})
            claim = {"_id": ObjectId(), "team_id": str(team_id), "player_id": "new-guy", "drop_player_id": "drop-me", "bid_amount": 10, "status": "pending"}
            await db.waiver_claims.insert_one(dict(claim))
            return await scenario(db, claim, league_id)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def state(db, claim, league_id):
    team = await db.teams.find_one({"_id": ObjectId(claim["team_id"])})
    budget = await db.waiver_budgets.find_one({"team_id": claim["team_id"], "league_id": league_id})
    stored = await db.waiver_claims.find_one({"_id": claim["_id"]})
    return sorted(team["roster"]), (budget["spent"], budget["remaining"]), stored["status"], "processed_at" in stored


def test_a_winning_claim_charges_the_budget_swaps_the_players_and_marks_the_claim_won():
    async def scenario(db, claim, league_id):
        assert await _finalize_winner(db, league_id, claim, "faab", NOW) is True
        return await state(db, claim, league_id)
    assert world(scenario) == (["keep-me", "new-guy"], (10.0, 40.0), "won", True)


def test_when_the_roster_write_fails_the_claim_the_budget_and_the_dropped_player_are_put_back():
    async def scenario(db, claim, league_id):
        failing = Proxy(db, teams=FailingCollection(db.teams, lambda u: u.get("$addToSet", {}).get("roster") == "new-guy"))
        assert await _finalize_winner(failing, league_id, claim, "faab", NOW) is False
        return await state(db, claim, league_id)
    assert world(scenario) == (["drop-me", "keep-me"], (0.0, 50.0), "pending", False)


def test_when_the_drop_write_fails_nothing_else_is_left_changed():
    async def scenario(db, claim, league_id):
        failing = Proxy(db, teams=FailingCollection(db.teams, lambda u: "$pull" in u))
        assert await _finalize_winner(failing, league_id, claim, "faab", NOW) is False
        return await state(db, claim, league_id)
    assert world(scenario) == (["drop-me", "keep-me"], (0.0, 50.0), "pending", False)


def test_a_failure_that_is_not_about_transactions_aborts_before_anything_is_written():
    async def scenario(db, claim, league_id):
        assert await _finalize_winner(Proxy(db, client=NoTransactions()), league_id, claim, "faab", NOW) is False
        return await state(db, claim, league_id)
    assert world(scenario) == (["drop-me", "keep-me"], (0.0, 50.0), "pending", False)


def test_a_failed_undo_is_logged_and_the_claim_is_still_reported_as_not_applied():
    async def scenario(db, claim, league_id):
        def fails(update):
            return update.get("$addToSet", {}).get("roster") in ("new-guy", "drop-me")
        failing = Proxy(db, teams=FailingCollection(db.teams, fails))
        assert await _finalize_winner(failing, league_id, claim, "faab", NOW) is False
        return await state(db, claim, league_id)
    roster, budget, status, processed = world(scenario)
    assert roster == ["keep-me"] and budget == (0.0, 50.0) and status == "pending" and processed is False, "the dropped player could not be put back, but the claim and the budget were"
