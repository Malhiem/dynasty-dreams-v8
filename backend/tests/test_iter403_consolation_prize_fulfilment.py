"""Consolation prizes: a draft lottery boost moves the winner's next first-round pick up, or compensates with another pick when they have none."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import awards

NEXT_YEAR = datetime.now(timezone.utc).year + 1


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"awards_{uuid.uuid4().hex[:10]}"]
    monkeypatch.setattr(awards, "_deps", {**awards._deps, "db": db})
    try:
        yield {"db": db, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def team(world, name="Winners"):
    return str(world["run"](world["db"].teams.insert_one({"name": name})).inserted_id)


def test_a_lottery_boost_moves_the_winners_first_round_pick_up_but_never_above_pick_one(world):
    db, run = world["db"], world["run"]
    winner = team(world)
    run(db.draft_picks.insert_one({"league_id": "L", "year": NEXT_YEAR, "round": 1, "current_team_id": winner, "pick_number": 10}))
    applied = run(awards.apply_consolation_prize("L", winner, {"type": "draft_lottery_boost", "lottery_boost_spots": 4}))
    assert applied["steps"] == [f"Moved {NEXT_YEAR} R1 pick up 4 slot(s) to pick #6"]
    pick = run(db.draft_picks.find_one({"current_team_id": winner}))
    assert pick["pick_number"] == 6 and pick["lottery_boost_applied"] == 4
    run(awards.apply_consolation_prize("L", winner, {"type": "draft_lottery_boost", "lottery_boost_spots": 20}))
    assert run(db.draft_picks.find_one({"current_team_id": winner}))["pick_number"] == 1


def test_a_boost_of_nothing_changes_nothing_and_a_winner_without_a_first_gets_a_compensation_pick(world):
    db, run = world["db"], world["run"]
    winner = team(world)
    assert run(awards.apply_consolation_prize("L", winner, {"type": "draft_lottery_boost", "lottery_boost_spots": 0})) == {"type": "draft_lottery_boost", "steps": []}
    assert run(db.draft_picks.count_documents({})) == 0
    applied = run(awards.apply_consolation_prize("L", winner, {"type": "draft_lottery_boost", "lottery_boost_spots": 3, "fallback_pick_round": 3, "fallback_pick_year": 2030}))
    assert applied["steps"] == ["1st-rounder unavailable — awarded compensation R3 pick in 2030"]
    pick = run(db.draft_picks.find_one({}))
    assert (pick["round"], pick["year"], pick["current_team_id"], pick["current_team_name"], pick["pick_type"]) == (3, 2030, winner, "Winners", "compensation")
    assert pick["reason"] == "consolation_winner_no_r1_available" and pick["pick_number"] is None
    run(awards.apply_consolation_prize("L", winner, {"type": "draft_lottery_boost", "lottery_boost_spots": 3}))
    assert run(db.draft_picks.find({"year": NEXT_YEAR, "round": 2}).to_list(5))[0]["reason"] == "consolation_winner_no_r1_available", "the default compensation is a second-rounder next year"


def test_a_compensation_prize_adds_a_pick_and_a_custom_prize_is_only_logged_for_the_commissioner_to_fulfil(world):
    db, run = world["db"], world["run"]
    winner = team(world)
    applied = run(awards.apply_consolation_prize("L", winner, {"type": "compensation_pick"}))
    assert applied["steps"] == [f"Awarded compensation R2 pick in {NEXT_YEAR}"] and run(db.draft_picks.find_one({}))["reason"] == "consolation_winner"
    custom = run(awards.apply_consolation_prize("L", winner, {"type": "custom", "custom_details": "Bragging rights"}))
    assert custom["steps"] == ["Custom prize 'Bragging rights' logged for manual fulfilment"] and run(db.draft_picks.count_documents({})) == 1
    assert run(awards.apply_consolation_prize("L", winner, {"type": "unheard-of"})) == {"type": "unheard-of", "steps": []}
    assert run(awards.apply_consolation_prize("L", str(ObjectId()), {"type": "compensation_pick"}))["steps"], "a deleted team still gets its pick recorded"
    assert run(db.draft_picks.find({"current_team_name": None}).to_list(5))
