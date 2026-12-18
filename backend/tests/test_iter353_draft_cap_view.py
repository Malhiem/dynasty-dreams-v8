"""Draft cap side rail: who may see it, the no-cap shortcut, and per-team usage/over-cap flags."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


@pytest.fixture
def board(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    rival = security_users()
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"name": "Alpha", "roster": []}})
    rival_team = str(db.teams.insert_one({"league_id": league_id, "name": "Zeta", "owner_id": rival["id"], "roster": []}).inserted_id)
    tag = uuid.uuid4().hex[:6]
    def make(name, **fields):
        return str(db.players.insert_one({"name": f"{name} {tag}", "position": "C", **fields}).inserted_id)
    players = [make("Contracted", contract={"aav": 6_000_000}), make("Capped", cap_hit=3_000_000), make("Salaried", salary=2_000_000), make("Unpriced")]
    draft_id = str(db.drafts.insert_one({"league_id": league_id, "status": "in_progress", "type": "snake", "total_rounds": 4, "team_order": [private_team["id"], rival_team]}).inserted_id)
    for number, (pid, team) in enumerate(zip(players, [private_team["id"], private_team["id"], rival_team, rival_team]), start=1):
        db.draft_picks.insert_one({"draft_id": draft_id, "league_id": league_id, "team_id": team, "player_id": pid, "pick_number": number, "round": 1})
    db.draft_picks.insert_one({"draft_id": draft_id, "league_id": league_id, "team_id": rival_team, "player_id": None, "pick_number": 5, "round": 2})
    yield {"db": db, "league_id": league_id, "draft_id": draft_id, "owner": private_team["owner"], "rival": rival, "stranger": security_users(), "alpha": private_team["id"], "zeta": rival_team}
    db.drafts.delete_many({"league_id": league_id})
    db.draft_picks.delete_many({"league_id": league_id})
    db.players.delete_many({"_id": {"$in": [ObjectId(p) for p in players]}})


def status(board, who="owner", draft_id=None):
    headers = board[who]["headers"] if who else {}
    return requests.get(f"{API_URL}/api/drafts/{draft_id or board['draft_id']}/cap-status", headers=headers, timeout=30)


def test_the_cap_view_needs_a_member_and_a_real_draft(board):
    assert status(board, None).status_code == 401
    assert status(board, "stranger").status_code == 403
    assert status(board, "owner", str(ObjectId())).status_code == 404
    assert status(board, "owner", "nope").status_code in (400, 404)
    board["db"].drafts.update_one({"_id": ObjectId(board["draft_id"])}, {"$unset": {"league_id": ""}})
    assert status(board).status_code == 400
    board["db"].drafts.update_one({"_id": ObjectId(board["draft_id"])}, {"$set": {"league_id": str(ObjectId())}})
    assert status(board).status_code == 404


def test_without_a_salary_cap_the_view_is_empty_but_carries_the_defaults(board):
    board["db"].leagues.update_one({"_id": ObjectId(board["league_id"])}, {"$set": {"salary_cap_enabled": False, "default_rookie_aav": 800_000, "minors_cap_treatment": "half"}})
    body = status(board).json()
    assert body["salary_cap_enabled"] is False and body["teams"] == [] and body["my_team_id"] is None
    assert body["default_rookie_aav"] == 800_000 and body["minors_cap_treatment"] == "half"
    board["db"].leagues.update_one({"_id": ObjectId(board["league_id"])}, {"$set": {"salary_cap_enabled": True, "salary_cap": 0}})
    assert status(board).json()["salary_cap_enabled"] is False, "a cap of zero is no cap"


def test_with_a_cap_each_team_shows_what_it_has_drafted_and_who_is_over(board):
    db = board["db"]
    players = [str(p["_id"]) for p in db.players.find({"_id": {"$in": [ObjectId(pk["player_id"]) for pk in db.draft_picks.find({"draft_id": board["draft_id"], "player_id": {"$ne": None}})]}})]
    picked = {pk["player_id"]: pk["team_id"] for pk in db.draft_picks.find({"draft_id": board["draft_id"], "player_id": {"$ne": None}})}
    for team_id in (board["alpha"], board["zeta"]):
        db.teams.update_one({"_id": ObjectId(team_id)}, {"$set": {"roster": [pid for pid in players if picked[pid] == team_id]}})
    db.drafts.update_one({"_id": ObjectId(board["draft_id"])}, {"$set": {"picks": [{"team_id": team, "player_id": pid} for pid, team in picked.items()]}})
    db.leagues.update_one({"_id": ObjectId(board["league_id"])}, {"$set": {"salary_cap_enabled": True, "salary_cap": 8_000_000, "default_rookie_aav": 1_000_000, "salary_adherence_mode": "informal"}})
    body = status(board, "rival").json()
    assert body["salary_cap_enabled"] is True and body["salary_cap"] == 8_000_000 and body["my_team_id"] == board["zeta"] and body["approaching_pct"] == 90
    teams = {t["team_id"]: t for t in body["teams"]}
    assert set(teams) == {board["alpha"], board["zeta"]}
    for team in teams.values():
        assert team["salary_cap"] == 8_000_000 and team["remaining"] == team["salary_cap"] - team["salary_used"]
        assert team["over_cap"] == (team["remaining"] < 0)
    assert teams[board["alpha"]]["picks_count"] == 2 and teams[board["zeta"]]["picks_count"] == 2
    ordered = [t["percent_used"] for t in body["teams"]]
    assert ordered == sorted(ordered, reverse=True), "the team closest to the cap is listed first"
    assert status(board).json()["my_team_id"] == board["alpha"]
    db.leagues.update_one({"_id": ObjectId(board["league_id"])}, {"$set": {"salary_cap": 1_000_000}})
    tight = {t["team_id"]: t for t in status(board).json()["teams"]}
    assert tight[board["alpha"]]["over_cap"] is True and tight[board["alpha"]]["approaching"] is True and tight[board["alpha"]]["remaining"] < 0
