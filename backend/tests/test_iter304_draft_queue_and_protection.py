"""Draft queue, scouting shortlist and protection-list toggles: who may write, who may read, and what is stored."""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _join(db, league_id, user, name):
    """Give `user` a team the way the app does (POST /api/teams), without opening the league to anyone else."""
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"is_private": False}})
    try:
        response = requests.post(f"{API_URL}/api/teams", json={"name": name, "league_id": league_id}, headers=user["headers"], timeout=20)
    finally:
        db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"is_private": True}})
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.fixture
def league(private_team, security_db, security_users):
    """Commissioner (owns `team`), one manager with `their_team`, one more member, and a stranger."""
    db, lid = security_db, private_team["league_id"]
    manager, member, stranger = security_users(), security_users(), security_users()
    their_team = _join(db, lid, manager, "Manager team")
    _join(db, lid, member, "Member team")
    try:
        yield {"db": db, "id": lid, "team": private_team["id"], "their_team": their_team,
               "commissioner": private_team["owner"]["headers"], "manager": manager["headers"],
               "member": member["headers"], "stranger": stranger["headers"]}
    finally:
        db.protection_lists.delete_many({"league_id": lid})
        db.teams.delete_many({"league_id": lid})


def _put(path, body, headers=None):
    return requests.put(f"{API_URL}{path}", json=body, headers=headers or {}, timeout=20)


# ── Draft queue ─────────────────────────────────────────────────────────────────────────────────────────────

def test_the_owner_saves_a_queue_with_duplicates_dropped_and_the_order_kept(league):
    path = f"/api/teams/{league['their_team']}/draft-queue"
    response = _put(path, {"player_ids": ["b", "a", "b", "c", "a"]}, league["manager"])
    assert response.status_code == 200, response.text
    assert response.json() == {"team_id": league["their_team"], "draft_queue": ["b", "a", "c"], "size": 3}
    read = requests.get(f"{API_URL}{path}", headers=league["manager"], timeout=20)
    assert read.json()["draft_queue"] == ["b", "a", "c"]


def test_a_queue_is_capped_at_100_players(league):
    ids = [f"p{i}" for i in range(150)]
    assert _put(f"/api/teams/{league['their_team']}/draft-queue", {"player_ids": ids}, league["manager"]).json()["size"] == 100


def test_the_commissioner_can_edit_and_read_any_queue_but_other_managers_cannot(league):
    path = f"/api/teams/{league['their_team']}/draft-queue"
    assert _put(path, {"player_ids": ["x"]}, league["commissioner"]).status_code == 200
    assert requests.get(f"{API_URL}{path}", headers=league["commissioner"], timeout=20).json()["draft_queue"] == ["x"]
    assert _put(path, {"player_ids": ["y"]}, league["member"]).status_code == 403
    assert requests.get(f"{API_URL}{path}", headers=league["member"], timeout=20).status_code == 403
    assert league["db"].teams.find_one({"_id": ObjectId(league["their_team"])})["draft_queue"] == ["x"]


def test_strangers_and_signed_out_callers_cannot_touch_a_queue(league):
    path = f"/api/teams/{league['their_team']}/draft-queue"
    assert _put(path, {"player_ids": []}).status_code == 401
    assert _put(path, {"player_ids": []}, league["stranger"]).status_code == 403
    assert requests.get(f"{API_URL}{path}", headers=league["stranger"], timeout=20).status_code == 403


# ── Shortlist ───────────────────────────────────────────────────────────────────────────────────────────────

def test_the_owner_saves_a_shortlist_capped_at_200(league):
    path = f"/api/teams/{league['their_team']}/shortlist"
    ids = [f"p{i}" for i in range(250)] + ["p1"]
    response = _put(path, {"player_ids": ids}, league["manager"])
    assert response.status_code == 200 and response.json()["size"] == 200
    assert requests.get(f"{API_URL}{path}", headers=league["manager"], timeout=20).json()["shortlist"][:2] == ["p0", "p1"]


def test_the_shortlist_is_writable_by_owner_and_commissioner_only(league):
    path = f"/api/teams/{league['their_team']}/shortlist"
    assert _put(path, {"player_ids": ["a"]}, league["commissioner"]).status_code == 200
    assert _put(path, {"player_ids": ["b"]}, league["member"]).status_code == 403
    assert _put(path, {"player_ids": ["b"]}).status_code == 401
    assert _put(path, {"player_ids": ["b"]}, league["stranger"]).status_code == 403
    assert requests.get(f"{API_URL}{path}", headers=league["stranger"], timeout=20).status_code == 403


# ── Protection list ─────────────────────────────────────────────────────────────────────────────────────────

def _toggle(league, team, body, headers):
    return requests.post(f"{API_URL}/api/leagues/{league['id']}/protection-list/{team}/toggle", json=body,
                         headers=headers, timeout=20)


def _saved(league, team, draft_type):
    return requests.get(f"{API_URL}/api/leagues/{league['id']}/protection-list/{team}", params={"draft_type": draft_type},
                        headers=league["commissioner"], timeout=20).json()


def test_toggling_a_player_adds_and_then_removes_them(league):
    team = league["their_team"]
    added = _toggle(league, team, {"player_id": "p1", "draft_type": "keeper"}, league["manager"])
    assert added.status_code == 200, added.text
    assert _saved(league, team, "keeper")["protected_player_ids"] == ["p1"]
    assert _saved(league, team, "keeper")["submitted"] is True
    _toggle(league, team, {"player_id": "p2", "draft_type": "keeper"}, league["manager"])
    _toggle(league, team, {"player_id": "p1", "draft_type": "keeper"}, league["manager"])
    assert _saved(league, team, "keeper")["protected_player_ids"] == ["p2"]


def test_a_list_nobody_has_saved_reads_as_empty(league):
    saved = _saved(league, league["team"], "expansion")
    assert saved["submitted"] is False and saved["protected_player_ids"] == []


def test_the_commissioner_can_edit_any_team_but_other_managers_cannot(league):
    team = league["their_team"]
    assert _toggle(league, team, {"player_id": "p1", "draft_type": "keeper"}, league["commissioner"]).status_code == 200
    assert _toggle(league, team, {"player_id": "p2", "draft_type": "keeper"}, league["member"]).status_code == 403
    assert _toggle(league, team, {"player_id": "p2", "draft_type": "keeper"}, league["stranger"]).status_code == 403
    assert _toggle(league, team, {"player_id": "p2", "draft_type": "keeper"}, {}).status_code == 401
    assert _saved(league, team, "keeper")["protected_player_ids"] == ["p1"]


def test_an_unknown_team_is_a_404_and_a_bad_draft_type_a_400(league):
    assert _toggle(league, "000000000000000000000001", {"player_id": "p"}, league["commissioner"]).status_code == 404
    assert _toggle(league, league["their_team"], {"player_id": "p", "draft_type": "fantasy"}, league["manager"]).status_code == 400


def test_a_team_from_another_league_cannot_be_edited_through_this_leagues_path(league):
    db = league["db"]
    other_league = str(ObjectId())
    manager_id = db.teams.find_one({"_id": ObjectId(league["their_team"])})["owner_id"]
    elsewhere = str(db.teams.insert_one({"league_id": other_league, "name": "Elsewhere", "owner_id": manager_id}).inserted_id)
    try:
        for who in ("manager", "commissioner"):
            response = _toggle(league, elsewhere, {"player_id": "p1", "draft_type": "keeper"}, league[who])
            assert response.status_code == 404, (who, response.text)
        assert db.protection_lists.count_documents({"team_id": elsewhere}) == 0
    finally:
        db.teams.delete_one({"_id": ObjectId(elsewhere)})


def test_the_draft_type_defaults_to_what_the_league_has_chosen(league):
    db, team = league["db"], league["their_team"]
    lid = ObjectId(league["id"])
    db.leagues.update_one({"_id": lid}, {"$set": {"next_draft_type": "keeper"}})
    _toggle(league, team, {"player_id": "k1"}, league["manager"])
    db.leagues.update_one({"_id": lid}, {"$set": {"next_draft_type": ""}, "$unset": {"keeper_config": ""}})
    db.leagues.update_one({"_id": lid}, {"$set": {"expansion_config": {"enabled": True}}})
    _toggle(league, team, {"player_id": "e1"}, league["manager"])
    db.leagues.update_one({"_id": lid}, {"$set": {"expansion_config": {}, "keeper_config": {"enabled": True}}})
    _toggle(league, team, {"player_id": "k2"}, league["manager"])
    db.leagues.update_one({"_id": lid}, {"$set": {"keeper_config": {}}})
    _toggle(league, team, {"player_id": "e2"}, league["manager"])
    assert _saved(league, team, "keeper")["protected_player_ids"] == ["k1", "k2"]
    assert _saved(league, team, "expansion")["protected_player_ids"] == ["e1", "e2"]


def test_expansion_and_keeper_lists_stop_at_the_leagues_cap(league):
    db, team, lid = league["db"], league["their_team"], ObjectId(league["id"])
    db.leagues.update_one({"_id": lid}, {"$set": {
        "expansion_config": {"protection": {"max_protected": 1}}, "keeper_config": {"num_keepers": 2}}})
    assert _toggle(league, team, {"player_id": "a", "draft_type": "expansion"}, league["manager"]).status_code == 200
    over = _toggle(league, team, {"player_id": "b", "draft_type": "expansion"}, league["manager"])
    assert over.status_code == 400 and "more than 1" in over.text
    assert _saved(league, team, "expansion")["protected_player_ids"] == ["a"]
    for pid in ("a", "b"):
        assert _toggle(league, team, {"player_id": pid, "draft_type": "keeper"}, league["manager"]).status_code == 200
    third = _toggle(league, team, {"player_id": "c", "draft_type": "keeper"}, league["manager"])
    assert third.status_code == 400 and "more than 2" in third.text
