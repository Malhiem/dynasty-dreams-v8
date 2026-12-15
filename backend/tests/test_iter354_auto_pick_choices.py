"""Who an automatic pick selects: the manager's queue, best available, draft criteria, traded picks, and the end of the draft."""
import pytest
from bson import ObjectId

from security_http_fixtures import security_db, security_users  # noqa: F401
from test_iter233_auto_pick_authorization import _fire, _state, cast, seed_draft  # noqa: F401  (fixtures + helpers)


def team_ids(db, draft_id):
    return {abbr: t["id"] for abbr, t in db.drafts.find_one({"_id": ObjectId(draft_id)})["team_map"].items()}


def players(db):
    return {p["name"]: str(p["_id"]) for p in db.players.find({"name": {"$regex": "^i233 Player"}})}


def fire_as_commissioner(draft_id, cast):
    return _fire(draft_id, cast["commissioner"]["headers"])


def test_the_managers_queue_is_used_first_skipping_ids_that_are_gone_or_already_taken(seed_draft, cast, security_db):
    draft_id = seed_draft([cast["commissioner"], cast["member"]])
    ids = players(security_db)
    drafted = ids["i233 Player 1"]
    security_db.drafts.update_one({"_id": ObjectId(draft_id)}, {"$set": {"picks": [{"overall": 0, "player_id": drafted}]}})
    wanted = ids["i233 Player 5"]
    security_db.teams.update_one({"_id": ObjectId(team_ids(security_db, draft_id)["T1"])}, {"$set": {"draft_queue": ["not-an-id", str(ObjectId()), drafted, wanted, ids["i233 Player 2"]]}})
    assert fire_as_commissioner(draft_id, cast).status_code == 200
    pick = _state(security_db, draft_id)[2][-1]
    assert pick["player_id"] == wanted and pick["auto_pick_via"] == "queue"


def test_a_manager_who_prefers_best_available_ignores_their_queue(seed_draft, cast, security_db):
    draft_id = seed_draft([cast["commissioner"], cast["member"]])
    ids = players(security_db)
    security_db.teams.update_one({"_id": ObjectId(team_ids(security_db, draft_id)["T1"])},
                                 {"$set": {"draft_queue": [ids["i233 Player 6"]], "auto_pick_preference": "best_available"}})
    assert fire_as_commissioner(draft_id, cast).status_code == 200
    pick = _state(security_db, draft_id)[2][-1]
    assert pick["auto_pick_via"] == "top_eligible"
    best = security_db.players.find_one({"name": {"$regex": "^i233 Player"}}, sort=[("points", -1)])
    assert pick["player_id"] == str(best["_id"])


def test_the_draft_criteria_decide_which_pool_the_fallback_draws_from(seed_draft, cast, security_db):
    security_db.players.update_one({"name": "i233 Player 3"}, {"$set": {"player_type": "prospect", "points": 1}})
    try:
        prospects_only = seed_draft([cast["commissioner"], cast["member"]], player_criteria=["prospects"])
        assert fire_as_commissioner(prospects_only, cast).status_code == 200
        chosen = security_db.players.find_one({"_id": ObjectId(_state(security_db, prospects_only)[2][-1]["player_id"])})
        assert chosen["player_type"] == "prospect", "a prospects-only draft never takes a regular skater"
        regular = seed_draft([cast["commissioner"], cast["member"]], player_criteria="open")
        assert fire_as_commissioner(regular, cast).status_code == 200
        chosen = security_db.players.find_one({"_id": ObjectId(_state(security_db, regular)[2][-1]["player_id"])})
        assert chosen["player_type"] != "prospect"
        everyone = seed_draft([cast["commissioner"], cast["member"]], player_criteria="all")
        assert fire_as_commissioner(everyone, cast).status_code == 200
    finally:
        security_db.players.update_one({"name": "i233 Player 3"}, {"$set": {"player_type": "skater"}})


def test_a_traded_pick_is_made_for_the_team_that_now_owns_it(seed_draft, cast, security_db):
    draft_id = seed_draft([cast["commissioner"], cast["member"]])
    teams = team_ids(security_db, draft_id)
    league_id = security_db.drafts.find_one({"_id": ObjectId(draft_id)})["league_id"]
    security_db.draft_picks.insert_one({"league_id": league_id, "draft_id": draft_id, "round": 1, "original_team_id": teams["T1"], "current_team_id": teams["T2"]})
    try:
        assert fire_as_commissioner(draft_id, cast).status_code == 200
        assert _state(security_db, draft_id)[2][-1]["team_id"] == teams["T2"]
    finally:
        security_db.draft_picks.delete_many({"league_id": league_id})


def test_the_last_pick_completes_the_draft_and_stale_requests_are_refused(seed_draft, cast, security_db):
    draft_id = seed_draft([cast["commissioner"], cast["member"]], total_rounds=1, current_pick=2)
    stale = _fire(draft_id, cast["commissioner"]["headers"], expected_pick=1)
    assert stale.status_code == 409 and "already advanced" in stale.text
    assert fire_as_commissioner(draft_id, cast).status_code == 200
    assert security_db.drafts.find_one({"_id": ObjectId(draft_id)})["status"] == "completed"
    assert fire_as_commissioner(draft_id, cast).status_code == 400
    assert _fire(str(ObjectId()), cast["commissioner"]["headers"]).status_code in (403, 404)
