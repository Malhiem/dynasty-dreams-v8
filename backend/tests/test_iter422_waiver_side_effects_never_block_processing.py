"""A broken activity log, notification or broadcast never stops a waiver win from being applied."""
from bson import ObjectId

from services.waiver_engine import process_pending_claims
from tests.test_iter330_waiver_engine_rules import NOW, claim, league, player, run, status, team


def test_the_win_is_applied_even_when_the_log_the_notification_and_the_broadcast_all_fail():
    async def scenario(db):
        lid = await league(db, "faab")
        target = await player(db)
        rich, poor = await team(db, lid, "Rich", owner_id="u-rich"), await team(db, lid, "Poor", owner_id="u-poor")
        await db.waiver_budgets.insert_many([{"league_id": lid, "team_id": rich, "spent": 0, "remaining": 100}, {"league_id": lid, "team_id": poor, "spent": 0, "remaining": 100}])
        high, low = await claim(db, lid, rich, "Rich", target, bid=30), await claim(db, lid, poor, "Poor", target, bid=10)
        attempts = []

        async def broken_log(*args, **kwargs):
            attempts.append("log")
            raise RuntimeError("activity store down")

        async def broken_notification(*args, **kwargs):
            attempts.append("notify")
            raise RuntimeError("notification service down")

        async def broken_broadcast(*args, **kwargs):
            attempts.append("broadcast")
            raise RuntimeError("socket down")

        result = await process_pending_claims(db, lid, now=NOW, log_activity=broken_log, create_notification=broken_notification, broadcast=broken_broadcast)
        assert result["processed"] == 1 and result["results"][0]["winner"] == "Rich"
        assert (await status(db, high))["status"] == "won" and (await status(db, low))["status"] == "lost"
        assert target in (await db.teams.find_one({"_id": ObjectId(rich)}))["roster"]
        assert (await db.waiver_budgets.find_one({"team_id": rich}))["remaining"] == 70
        assert {"log", "notify", "broadcast"} <= set(attempts), "each side effect was tried"
        assert (await db.leagues.find_one({"_id": ObjectId(lid)}))["waivers_last_processed_at"] == NOW.isoformat()
    run(scenario)
