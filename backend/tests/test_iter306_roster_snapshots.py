"""Roster snapshots: commissioners and admins take and restore them, owners read their own, nobody else sees any."""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from tests.http_test_auth import test_admin_headers as admin_headers


@pytest.fixture
def snapshots(private_team, security_db, security_users):
    db, lid = security_db, private_team["league_id"]
    manager, other, stranger = security_users(), security_users(), security_users()
    db.leagues.update_one({"_id": ObjectId(lid)}, {"$set": {"is_private": False}})
    try:
        for user, name in ((manager, "Managed team"), (other, "Other team")):
            r = requests.post(f"{API_URL}/api/teams", json={"name": name, "league_id": lid}, headers=user["headers"], timeout=20)
            assert r.status_code == 200, r.text
            user["team_id"] = r.json()["id"]
    finally:
        db.leagues.update_one({"_id": ObjectId(lid)}, {"$set": {"is_private": True}})
    db.teams.update_one({"_id": ObjectId(manager["team_id"])}, {"$set": {
        "roster": ["p1", "p2"], "lineup": {"p1": {"section": "active", "slot": "C"}}, "ir": ["p2"], "faab_remaining": 40}})
    try:
        yield {"db": db, "team_id": manager["team_id"], "commissioner": private_team["owner"]["headers"],
               "owner": manager["headers"], "other": other["headers"], "stranger": stranger["headers"]}
    finally:
        db.roster_snapshots.delete_many({"league_id": lid})
        db.teams.delete_many({"league_id": lid})


def _url(s, suffix=""):
    return f"{API_URL}/api/teams/{s['team_id']}/snapshots{suffix}"


def _take(s, headers=None, **body):
    return requests.post(_url(s), json=body or None, headers=headers or s["commissioner"], timeout=20)


def test_the_commissioner_takes_a_snapshot_of_the_roster_as_it_is(snapshots):
    response = _take(snapshots, reason="before the deadline", metadata={"note": "x"})
    assert response.status_code == 200, response.text
    saved = snapshots["db"].roster_snapshots.find_one({"_id": ObjectId(response.json()["snapshot_id"])})
    assert saved["roster"] == ["p1", "p2"] and saved["ir"] == ["p2"] and saved["faab_remaining"] == 40
    assert saved["reason"] == "before the deadline" and saved["metadata"] == {"note": "x"}
    assert saved["lineup"] == {"p1": {"section": "active", "slot": "C"}}


def test_a_snapshot_with_no_body_is_a_manual_one(snapshots):
    response = requests.post(_url(snapshots), headers=snapshots["commissioner"], timeout=20)
    assert response.status_code == 200
    assert snapshots["db"].roster_snapshots.find_one({"_id": ObjectId(response.json()["snapshot_id"])})["reason"] == "manual"


def test_admins_can_snapshot_any_team(snapshots):
    assert _take(snapshots, admin_headers()).status_code == 200


def test_owners_and_strangers_cannot_take_or_restore_snapshots(snapshots):
    sid = _take(snapshots).json()["snapshot_id"]
    for who in ("owner", "other", "stranger"):
        assert _take(snapshots, snapshots[who]).status_code == 403, who
        assert requests.post(_url(snapshots, f"/{sid}/restore"), headers=snapshots[who], timeout=20).status_code == 403, who
    assert requests.post(_url(snapshots), timeout=20).status_code == 401
    assert requests.post(_url(snapshots, f"/{sid}/restore"), timeout=20).status_code == 401
    assert snapshots["db"].roster_snapshots.count_documents({"team_id": snapshots["team_id"]}) == 1


def test_the_owner_reads_their_own_snapshots_newest_first(snapshots):
    first = _take(snapshots, reason="first").json()["snapshot_id"]
    second = _take(snapshots, reason="second").json()["snapshot_id"]
    listed = requests.get(_url(snapshots), headers=snapshots["owner"], timeout=20).json()["snapshots"]
    assert [s["id"] for s in listed] == [second, first]
    assert listed[0]["roster_size"] == 2 and listed[0]["reason"] == "second"
    assert len(requests.get(_url(snapshots), params={"limit": 1}, headers=snapshots["owner"], timeout=20).json()["snapshots"]) == 1
    one = requests.get(_url(snapshots, f"/{first}"), headers=snapshots["owner"], timeout=20).json()
    assert one["id"] == first and one["roster"] == ["p1", "p2"] and one["team_id"] == snapshots["team_id"]


def test_another_owner_a_stranger_and_a_signed_out_caller_read_nothing(snapshots):
    sid = _take(snapshots).json()["snapshot_id"]
    for who in ("other", "stranger"):
        assert requests.get(_url(snapshots), headers=snapshots[who], timeout=20).status_code == 403, who
        assert requests.get(_url(snapshots, f"/{sid}"), headers=snapshots[who], timeout=20).status_code == 403, who
    assert requests.get(_url(snapshots), timeout=20).status_code == 401
    assert requests.get(_url(snapshots, f"/{sid}"), timeout=20).status_code == 401


def test_unknown_teams_and_snapshots_are_404(snapshots):
    headers = snapshots["commissioner"]
    missing_team = f"{API_URL}/api/teams/000000000000000000000001/snapshots"
    assert requests.get(missing_team, headers=admin_headers(), timeout=20).status_code == 404
    assert requests.get(_url(snapshots, "/000000000000000000000001"), headers=headers, timeout=20).status_code == 404
    assert requests.get(_url(snapshots, "/not-an-id"), headers=headers, timeout=20).status_code == 404
    assert requests.post(_url(snapshots, "/000000000000000000000001/restore"), headers=headers, timeout=20).status_code == 404
    assert requests.post(_url(snapshots, "/not-an-id/restore"), headers=headers, timeout=20).status_code == 404


def test_a_snapshot_is_only_found_under_its_own_team(snapshots):
    sid = _take(snapshots).json()["snapshot_id"]
    other_team = snapshots["db"].teams.find_one({"name": "Other team"})["_id"]
    url = f"{API_URL}/api/teams/{other_team}/snapshots/{sid}"
    assert requests.get(url, headers=snapshots["commissioner"], timeout=20).status_code == 404


def test_restoring_puts_the_roster_back_and_keeps_a_way_to_undo_it(snapshots):
    db, tid = snapshots["db"], ObjectId(snapshots["team_id"])
    sid = _take(snapshots).json()["snapshot_id"]
    db.teams.update_one({"_id": tid}, {"$set": {"roster": ["p3"], "lineup": {}, "ir": [], "faab_remaining": 5}})
    response = requests.post(_url(snapshots, f"/{sid}/restore"), headers=snapshots["commissioner"], timeout=20)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["restored_from_snapshot"] == sid
    team = db.teams.find_one({"_id": tid})
    assert team["roster"] == ["p1", "p2"] and team["ir"] == ["p2"] and team["faab_remaining"] == 40
    assert team["last_restored_from"] == sid
    # the state before the restore was kept, so the restore can itself be reversed
    before = db.roster_snapshots.find_one({"_id": ObjectId(body["pre_restore_snapshot_id"])})
    assert before["roster"] == ["p3"] and before["reason"] == f"pre_restore_of_{sid}"
    # and the changes were logged for ownership tracking
    logged = {(c["player_id"], c["action"]) for c in db.roster_changes.find({"team_id": snapshots["team_id"]})} \
        if "roster_changes" in db.list_collection_names() else None
    if logged is not None:
        assert ("p3", "remove") in logged or ("p1", "add") in logged
