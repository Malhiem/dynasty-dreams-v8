"""Draft pick actions: only a commissioner rewinds, swaps, pauses or seeds a draft, and missing drafts, stale turns and inactive drafts are refused."""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, user, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=user["headers"], timeout=20, **kw)


@pytest.fixture()
def draft(private_team, security_users, security_db):
    manager = security_users()
    league = private_team["league_id"]
    security_db.teams.insert_one({"league_id": league, "name": "Picker", "owner_id": manager["id"], "owner_name": manager["username"], "roster": []})
    doc = security_db.drafts.insert_one({"league_id": league, "status": "active", "current_pick": 3, "current_round": 1, "snake_draft": True, "team_abbrs": ["AAA", "BBB"], "picks": [], "timer_paused": False, "total_rounds": 2}).inserted_id
    yield {"id": str(doc), "league": league, "commissioner": private_team["owner"], "manager": manager}
    security_db.drafts.delete_one({"_id": doc})


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/drafts/{d}/undo", {"count": 1}), ("POST", "/drafts/{d}/picks/1/undo", {}), ("PATCH", "/drafts/{d}/picks/1", {"new_player_id": "x"}),
    ("POST", "/drafts/{d}/pause", None), ("POST", "/drafts/{d}/seed-picks", None),
])
def test_managers_cannot_run_commissioner_draft_actions_and_nothing_changes(draft, security_db, method, path, body):
    before = security_db.drafts.find_one({"_id": ObjectId(draft["id"])})
    refused = call(method, path.format(d=draft["id"]), draft["manager"], json=body)
    assert refused.status_code == 403
    assert security_db.drafts.find_one({"_id": ObjectId(draft["id"])}) == before


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/drafts/{d}/undo", {"count": 1}), ("POST", "/drafts/{d}/picks/1/undo", {}), ("PATCH", "/drafts/{d}/picks/1", {"new_player_id": "x"}),
    ("POST", "/drafts/{d}/pause", None), ("POST", "/drafts/{d}/seed-picks", None), ("POST", "/drafts/{d}/pick", {"player_id": "x"}),
])
def test_a_draft_that_does_not_exist_is_not_found(draft, method, path, body):
    answer = call(method, path.format(d=str(ObjectId())), draft["commissioner"], json=body)
    assert answer.status_code in (403, 404)


def test_the_commissioner_can_pause_and_resume_the_pick_clock(draft, security_db):
    assert call("POST", f"/drafts/{draft['id']}/pause", draft["commissioner"]).json() == {"paused": True}
    assert security_db.drafts.find_one({"_id": ObjectId(draft["id"])})["timer_paused"] is True
    assert call("POST", f"/drafts/{draft['id']}/pause", draft["commissioner"]).json() == {"paused": False}


def test_a_pick_is_refused_when_the_draft_is_not_running_or_the_turn_has_moved_on(draft, security_db):
    manager = draft["manager"]
    stale = call("POST", f"/drafts/{draft['id']}/pick", manager, json={"player_id": str(ObjectId()), "expected_pick": 2})
    assert stale.status_code == 409 and "Draft turn changed" in stale.json()["detail"]
    security_db.drafts.update_one({"_id": ObjectId(draft["id"])}, {"$set": {"status": "paused"}})
    idle = call("POST", f"/drafts/{draft['id']}/pick", manager, json={"player_id": str(ObjectId())})
    assert idle.status_code == 400 and idle.json()["detail"] == "Draft is not active"
    assert security_db.drafts.find_one({"_id": ObjectId(draft["id"])})["picks"] == []
