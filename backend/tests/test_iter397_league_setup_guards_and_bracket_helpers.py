"""League setup actions refuse non-commissioners and missing leagues; the playoff bracket helpers name rounds, seed consolation and crown champions."""
import asyncio
import os
import uuid

import pytest
from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from routes import leagues


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"leaguesetup_{uuid.uuid4().hex[:10]}"]
    caller = {"user": {"_id": "commish", "email": "commish@example.com"}}

    async def current_user(_request):
        return caller["user"]

    monkeypatch.setattr(leagues, "_deps", {**leagues._deps, "db": db, "get_current_user": current_user})
    try:
        yield {"db": db, "run": loop.run_until_complete, "caller": caller}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def league(world, **fields):
    return str(world["run"](world["db"].leagues.insert_one({"name": "L", "commissioner_id": "commish", **fields})).inserted_id)


def call(world, fn, *args):
    return world["run"](fn(*args, None))


GUARDED = [
    ("divisions", lambda lid: (leagues.update_divisions, lid, leagues.DivisionsUpdate(assignments=[]))),
    ("unlock", lambda lid: (leagues.unlock_divisions, lid)),
    ("schedule-put", lambda lid: (leagues.update_schedule_config, lid, leagues.ScheduleConfig())),
    ("setup-complete", lambda lid: (leagues.mark_setup_complete, lid)),
    ("setup-reset", lambda lid: (leagues.reset_setup_wizard, lid)),
]


@pytest.mark.parametrize("name,build", GUARDED)
def test_setup_actions_need_an_existing_league_and_a_commissioner(world, name, build):
    stranger_league = league(world, commissioner_id="someone-else", co_commissioners=[])
    missing = str(ObjectId())
    with pytest.raises(HTTPException) as gone:
        call(world, *build(missing))
    assert gone.value.status_code == 404
    with pytest.raises(HTTPException) as refused:
        call(world, *build(stranger_league))
    assert refused.value.status_code == 403 and refused.value.detail == "Commissioner only"
    assert "setup_wizard_complete" not in world["run"](world["db"].leagues.find_one({"_id": ObjectId(stranger_league)}))


def test_reading_schedule_settings_or_validating_setup_of_a_missing_league_is_a_404(world):
    for fn in (leagues.get_schedule_config, leagues.validate_setup_prerequisites):
        with pytest.raises(HTTPException) as gone:
            call(world, fn, str(ObjectId()))
        assert gone.value.status_code == 404 and gone.value.detail == "League not found"
    with pytest.raises(HTTPException) as gone:
        call(world, leagues.get_schedule_config, str(ObjectId()))


def test_a_co_commissioner_can_finish_and_reopen_the_setup_wizard_and_finishing_marks_every_section_done(world):
    lid = league(world, commissioner_id="someone-else", co_commissioners=["commish"])
    assert call(world, leagues.mark_setup_complete, lid) == {"setup_wizard_complete": True}
    saved = world["run"](world["db"].leagues.find_one({"_id": ObjectId(lid)}))
    assert saved["setup_wizard_completed_by"] == "commish@example.com" and all(saved["setup_progress"].values()) and len(saved["setup_progress"]) == 7
    assert saved["audit_log"][-1]["action"] == "setup_wizard_completed"
    assert call(world, leagues.reset_setup_wizard, lid) == {"setup_wizard_complete": False}


def test_setup_validation_names_what_is_missing_and_counts_open_slots(world):
    empty = league(world, max_teams=1)
    bad = call(world, leagues.validate_setup_prerequisites, empty)
    assert bad["ok"] is False and len(bad["issues"]) == 2 and "Roster size" in bad["issues"][0] and "at least 2" in bad["issues"][1]
    ready = league(world, max_teams=4, roster_spots=20)
    world["run"](world["db"].teams.insert_one({"league_id": ready, "name": "A"}))
    good = call(world, leagues.validate_setup_prerequisites, ready)
    assert good == {"ok": True, "issues": [], "teams_count": 1, "max_teams": 4, "open_slot_count": 3}


def slot(n):
    return {"team_id": f"t{n}", "seed": n}


def test_single_elimination_brackets_are_seeded_and_named_by_how_far_each_round_is_from_the_final():
    assert leagues._build_single_elim_rounds([slot(1)], "high_vs_low") == []
    eight = leagues._build_single_elim_rounds([slot(n) for n in range(1, 9)], "high_vs_low")
    assert [r["name"] for r in eight] == ["Quarterfinals", "Semifinals", "Championship"]
    assert [(m["high_seed"]["team_id"], m["low_seed"]["team_id"]) for m in eight[0]["matchups"]] == [("t1", "t8"), ("t2", "t7"), ("t3", "t6"), ("t4", "t5")]
    assert all(m["status"] == "projected" and m["projected_winner"] == m["high_seed"]["team_id"] for r in eight for m in r["matchups"])
    adjacent = leagues._build_single_elim_rounds([slot(n) for n in range(1, 5)], "adjacent", label_prefix="Consolation ")
    assert [r["name"] for r in adjacent] == ["Consolation Semifinals", "Consolation Championship"]
    assert [(m["high_seed"]["team_id"], m["low_seed"]["team_id"]) for m in adjacent[0]["matchups"]] == [("t1", "t2"), ("t3", "t4")]
    sixteen = leagues._build_single_elim_rounds([slot(n) for n in range(1, 17)], "high_vs_low")
    assert [r["name"] for r in sixteen] == ["Round of 16", "Quarterfinals", "Semifinals", "Championship"]
    assert leagues._build_single_elim_rounds([slot(n) for n in range(1, 33)], "high_vs_low")[0]["name"] == "Round of 32"


def test_a_consolation_bracket_takes_the_best_teams_below_the_playoff_cut_in_a_power_of_two():
    teams = [{"_id": ObjectId(), "name": f"T{n}", "wins": 20 - n, "points_for": 100.0 - n} for n in range(10)]
    slot_for = lambda team, seed: {"team_id": str(team["_id"]), "seed": seed}
    assert leagues._build_consolation_block({"consolation_enabled": False}, teams, slot_for, 4) is None
    assert leagues._build_consolation_block({"consolation_enabled": True}, teams[:4], slot_for, 4) is None, "nobody is below the cut"
    assert leagues._build_consolation_block({"consolation_enabled": True}, teams[:5], slot_for, 4) is None, "one team cannot play a bracket"
    block = leagues._build_consolation_block({"consolation_enabled": True, "consolation_teams": 5}, teams, slot_for, 4)
    assert block["size"] == 4 and block["seeding_method"] == "high_vs_low" and [s["seed"] for s in block["seeds"]] == [1, 2, 3, 4]
    assert [r["name"] for r in block["rounds"]] == ["Semifinals", "Championship"]
    assert leagues._build_consolation_block({"consolation_enabled": True, "consolation_teams": "many"}, teams, slot_for, 4)["size"] == 4
    assert leagues._build_consolation_block({"consolation_enabled": True, "consolation_teams": 2, "consolation_seeding_method": "adjacent"}, teams, slot_for, 4)["size"] == 2


def test_each_playoff_round_can_span_several_weeks():
    rounds = [{}, {}, {}, {}]
    leagues._annotate_rounds_with_week_lengths(rounds, {"1": {"length_weeks": 2}, 2: 3, "3": {"length_weeks": "bad"}, "4": {"length_weeks": 0}})
    assert [r["length_weeks"] for r in rounds] == [2, 3, 1, 1]
    plain = [{}]
    leagues._annotate_rounds_with_week_lengths(plain, None)
    leagues._annotate_rounds_with_week_lengths([], {"1": 5})
    assert plain == [{"length_weeks": 1}]


def test_a_completed_final_names_the_champion_and_runner_up_and_shows_prizes_only_once_decided(world):
    run = world["run"]
    champion, runner_up = ObjectId(), ObjectId()
    team_lookup = {str(champion): {"_id": champion, "name": "Champs", "logo_abbr": "CH", "owner_name": "Ann"}, str(runner_up): {"_id": runner_up, "name": "Seconds"}}
    final = {"matchups": [{"matchup_id": "m1", "status": "completed", "high_seed": {"team_id": str(runner_up)}, "low_seed": {"team_id": str(champion)}, "projected_winner": str(champion)}]}
    payout = {"champion_prize": 100, "runner_up_prize": 50, "consolation_prize": 10, "distributed_at": "2026-05-01", "note": "paid", "consolation_champion_team_id": "outside-team"}
    done = run(leagues._derive_champion_block([final], payout, team_lookup))
    assert done["decided"] is True and done["champion"]["team_name"] == "Champs" and done["champion"]["team_abbr"] == "CH" and done["runner_up"]["team_name"] == "Seconds"
    assert done["distributed"] is True and done["champion_prize"] == 100 and done["currency"] == "USD" and done["consolation_champion"] == {"team_id": "outside-team"}
    open_final = {"matchups": [{"matchup_id": "m1", "status": "scheduled", "high_seed": {"team_id": "a"}, "low_seed": {"team_id": "b"}}]}
    pending = run(leagues._derive_champion_block([open_final], payout, team_lookup))
    assert pending["decided"] is False and pending["champion"] is None and pending["distributed"] is False and "champion_prize" not in pending
    assert run(leagues._derive_champion_block([], None, {}))["final_matchup_id"] is None


def test_a_finished_playoff_game_is_won_by_the_stored_winner_else_the_higher_score_and_category_ties_wait_for_the_commissioner():
    assert leagues._settled_winner({"winner": "a", "home_team_id": "h", "away_team_id": "v", "home_score": 1, "away_score": 9}) == "a"
    assert leagues._settled_winner({"home_team_id": "h", "away_team_id": "v", "home_score": 5, "away_score": 3}) == "h"
    assert leagues._settled_winner({"home_team_id": "h", "away_team_id": "v", "home_score": 3, "away_score": 5}) == "v"
    assert leagues._settled_winner({"home_team_id": "h", "away_team_id": "v", "home_score": 3, "away_score": 3}) is None
    assert leagues._settled_winner({"home_team_id": "h", "away_team_id": "v", "home_score": 9, "away_score": 1, "home_categories_won": 4}) is None
