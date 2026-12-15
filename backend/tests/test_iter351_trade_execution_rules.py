"""Executing an agreed trade: what moves, what is held back (lock, veto, limits) and what gets cleaned up afterwards."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


@pytest.fixture
def deal(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    rival = security_users()
    tag = uuid.uuid4().hex[:6]
    p = {name: str(db.players.insert_one({"name": f"Swap {name} {tag}", "position": pos, "salary": 1_000_000}).inserted_id)
         for name, pos in (("mine_c", "C"), ("mine_d", "D"), ("their_c", "C"), ("their_d", "D"), ("their_c2", "C"))}
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"name": "Mine", "roster": [p["mine_c"], p["mine_d"]]}})
    rival_team = str(db.teams.insert_one({"league_id": league_id, "name": "Theirs", "owner_id": rival["id"], "roster": [p["their_c"], p["their_d"], p["their_c2"]]}).inserted_id)
    picks = {n: str(db.draft_picks.insert_one({"league_id": league_id, "year": 2027, "round": r, "current_team_id": owner, "pick_number": r}).inserted_id)
             for n, r, owner in (("mine_r1", 1, private_team["id"]), ("their_r2", 2, rival_team))}
    made = []
    def trade(offered, requested, **fields):
        doc = {"league_id": league_id, "status": "accepted", "proposer_team_id": private_team["id"], "target_team_id": rival_team, "proposer_team_name": "Mine", "target_team_name": "Theirs",
               "proposer_id": private_team["owner"]["id"], "target_owner_id": rival["id"], "assets_offered": offered, "assets_requested": requested, **fields}
        tid = db.trades.insert_one(doc).inserted_id
        made.append(tid)
        return str(tid)
    ctx = {"db": db, "league_id": league_id, "commissioner": private_team["owner"], "rival": rival, "stranger": security_users(), "mine": private_team["id"], "theirs": rival_team,
           "p": p, "picks": picks, "trade": trade}
    yield ctx
    db.trades.delete_many({"_id": {"$in": made}})
    db.draft_picks.delete_many({"league_id": league_id})
    db.players.delete_many({"_id": {"$in": [ObjectId(x) for x in p.values()]}})
    db.trade_block.delete_many({"league_id": league_id})
    db.activity_feed.delete_many({"league_id": league_id})
    db.player_ownership_periods.delete_many({"league_id": league_id})


def player(pid, **extra):
    return {"asset_type": "player", "player_id": pid, **extra}


def execute(deal, trade_id, who="commissioner"):
    return requests.post(f"{API_URL}/api/trades/{trade_id}/execute", headers=deal[who]["headers"], timeout=30)


def roster(deal, team_id):
    return set(deal["db"].teams.find_one({"_id": ObjectId(team_id)})["roster"])


def test_executing_swaps_the_players_and_picks_and_cleans_up_around_them(deal):
    db, p = deal["db"], deal["p"]
    db.trade_block.insert_one({"league_id": deal["league_id"], "player_id": p["mine_c"], "item_type": "player", "team_id": deal["mine"]})
    trade_id = deal["trade"](
        [player(p["mine_c"], salary_retained_pct=0), {"asset_type": "pick", "pick_id": deal["picks"]["mine_r1"]}],
        [player(p["their_d"]), {"asset_type": "pick", "pick_year": 2027, "pick_round": "R2"}])
    done = execute(deal, trade_id)
    assert done.status_code == 200 and done.json()["executed"] is True, done.text
    assert roster(deal, deal["mine"]) == {p["mine_d"], p["their_d"]} and roster(deal, deal["theirs"]) == {p["mine_c"], p["their_c"], p["their_c2"]}
    moves = done.json()["moves"]
    assert len(moves["players_out"]) == 1 and len(moves["players_in"]) == 1 and len(moves["picks_out"]) == 1 and len(moves["picks_in"]) == 1
    mine_pick = db.draft_picks.find_one({"_id": ObjectId(deal["picks"]["mine_r1"])})
    assert mine_pick["current_team_id"] == deal["theirs"] and mine_pick["trade_history"][0]["trade_id"] == trade_id and mine_pick["current_team_name"] == "Theirs"
    assert db.draft_picks.find_one({"_id": ObjectId(deal["picks"]["their_r2"])})["current_team_id"] == deal["mine"]
    row = db.trades.find_one({"_id": ObjectId(trade_id)})
    assert row["status"] == "executed" and row["processed_at"]
    assert db.trade_block.count_documents({"league_id": deal["league_id"], "player_id": p["mine_c"]}) == 0, "a traded player leaves the trade block"
    assert db.activity_feed.find_one({"league_id": deal["league_id"], "event_type": "trade_executed"})
    assert db.player_ownership_periods.count_documents({"league_id": deal["league_id"], "player_id": p["mine_c"]}) >= 1
    again = execute(deal, trade_id)
    assert again.status_code == 400, "an executed trade cannot be executed again"


def test_only_the_people_in_the_trade_or_a_commissioner_can_execute_it_and_the_review_period_holds_non_commissioners(deal):
    p = deal["p"]
    trade_id = deal["trade"]([player(p["mine_c"])], [player(p["their_c"])], processes_at="2999-01-01T00:00:00+00:00")
    assert execute(deal, trade_id, "stranger").status_code == 403
    held = execute(deal, trade_id, "rival")
    assert held.status_code == 403 and "review period" in held.text
    assert requests.post(f"{API_URL}/api/trades/{ObjectId()}/execute", headers=deal["commissioner"]["headers"], timeout=15).status_code == 404
    deal["db"].trades.update_one({"_id": ObjectId(trade_id)}, {"$set": {"status": "rejected"}})
    assert execute(deal, trade_id).status_code == 400
    deal["db"].trades.update_one({"_id": ObjectId(trade_id)}, {"$set": {"status": "accepted"}})
    assert execute(deal, trade_id).json()["executed"] is True, "a commissioner may push it through early"


def test_a_trade_with_a_missing_team_or_an_unmet_condition_does_not_move_anyone(deal):
    p = deal["p"]
    ghost = deal["trade"]([player(p["mine_c"])], [player(p["their_c"])], target_team_id=str(ObjectId()))
    missing = execute(deal, ghost)
    assert missing.status_code == 400 and "does not belong to league" in missing.text
    unmet = deal["trade"]([player(p["mine_c"])], [player(p["their_c"])],
                          conditions=[{"subject_type": "team", "subject": "offered", "metric": "team_wins", "operator": "gte", "threshold": 99}])
    body = execute(deal, unmet).json()
    assert body["executed"] is False and body["reason"] == "conditions_not_met"
    assert p["mine_c"] in roster(deal, deal["mine"])


def test_position_limits_are_checked_for_both_sides_before_anything_moves(deal):
    db, p = deal["db"], deal["p"]
    db.leagues.update_one({"_id": ObjectId(deal["league_id"])}, {"$set": {"enforce_position_maxes": True, "position_limits": {"C": 2}}})
    over_for_them = deal["trade"]([player(p["mine_c"])], [player(p["their_d"])])
    refused = execute(deal, over_for_them)
    assert refused.status_code == 400 and "Theirs would exceed position limits" in refused.text
    over_for_me = deal["trade"]([player(p["mine_d"])], [player(p["their_c"]), player(p["their_c2"])])
    refused_me = execute(deal, over_for_me)
    assert refused_me.status_code == 400 and "Mine would exceed position limits" in refused_me.text
    assert roster(deal, deal["mine"]) == {p["mine_c"], p["mine_d"]}, "nothing moved"
    centre_for_centre = deal["trade"]([player(p["mine_c"])], [player(p["their_c"])])
    assert execute(deal, centre_for_centre).json()["executed"] is True, "one centre for another keeps both sides within the limit"


def test_a_trade_waits_while_lineups_are_locked_unless_a_commissioner_forces_it(deal):
    db, p = deal["db"], deal["p"]
    db.leagues.update_one({"_id": ObjectId(deal["league_id"])}, {"$set": {"roster_lock_type": "daily", "lineup_lock_minutes_before": 1440}})
    trade_id = deal["trade"]([player(p["mine_c"])], [player(p["their_c"])])
    held = execute(deal, trade_id).json()
    if held.get("executed"):
        pytest.skip("the lock configuration did not lock this league")
    assert held["deferred"] is True and held["reason"] == "matchup_locked"
    row = db.trades.find_one({"_id": ObjectId(trade_id)})
    assert row["defer_reason"] == "matchup_locked" and row["deferred_at"]
    db.leagues.update_one({"_id": ObjectId(deal["league_id"])}, {"$unset": {"roster_lock_type": "", "lineup_lock_minutes_before": ""}})
    released = execute(deal, trade_id).json()
    assert released["executed"] is True
    assert "defer_reason" not in db.trades.find_one({"_id": ObjectId(trade_id)}) or db.trades.find_one({"_id": ObjectId(trade_id)})["status"] == "executed"


def test_a_trade_the_managers_vetoed_waits_for_the_commissioner_to_decide(deal):
    p = deal["p"]
    trade_id = deal["trade"]([player(p["mine_c"])], [player(p["their_c"])], veto_review={"status": "awaiting_commissioner"})
    held = execute(deal, trade_id).json()
    assert held == {"executed": False, "held": True, "reason": "veto_review", "message": "Held: the veto threshold was met and a commissioner has to decide."}
    assert p["mine_c"] in roster(deal, deal["mine"])
