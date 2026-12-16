"""Platform-admin player tools: browsing the pool, bulk CSV import, manual status-change notices and the diff-sync that notifies rostering managers."""
import os
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def call(method, headers, path, **kwargs):
    return requests.request(method, f"{API_URL}/api/admin/players/{path}", headers=headers, timeout=30, **kwargs)


@pytest.fixture()
def pool(security_db):
    tag = "Zq" + uuid.uuid4().hex[:6]
    rows = [
        {"name": f"{tag} Alpha", "team": "EDM", "position": "C", "league_status": "NHL"},
        {"name": f"{tag} Bravo", "team": "TOR", "position": "D"},
        {"name": f"{tag} Charlie", "team": "EDM", "position": "G", "league_status": None},
        {"name": f"{tag} Delta", "team": "EDM", "position": "C", "league_status": "AHL"},
        {"name": f"{tag} Echo", "team": "Oshawa", "position": "LW", "league_status": "Draft Eligible", "draft_year": 2027},
    ]
    ids = [r.inserted_id for r in [security_db.players.insert_one(dict(row)) for row in rows]]
    yield tag
    security_db.players.delete_many({"_id": {"$in": ids}})


def test_the_player_browser_filters_by_text_team_position_and_league_status_and_pages_the_results(admin, pool):
    def names(**params):
        body = call("GET", admin, "verify", params={"search": pool, "limit": 50, **params}).json()
        return [p["name"].split()[1] for p in body["players"]]

    assert names() == ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]
    assert names(nhl_team="edm") == ["Alpha", "Charlie", "Delta"], "the team filter ignores case"
    assert names(position="c") == ["Alpha", "Delta"]
    assert names(league_status="AHL") == ["Delta"] and names(league_status="Draft Eligible") == ["Echo"]
    assert names(league_status="nhl") == ["Alpha", "Bravo", "Charlie"], "an NHL filter keeps players with no status on file and still honours the text search"
    assert names(league_status="NHL", nhl_team="EDM", position="G") == ["Charlie"]
    page = call("GET", admin, "verify", params={"search": pool, "limit": 2, "page": 2}).json()
    assert (page["total"], page["pages"], page["page"], page["limit"]) == (5, 3, 2, 2) and [p["name"].split()[1] for p in page["players"]] == ["Charlie", "Delta"]
    bravo = next(p for p in call("GET", admin, "verify", params={"search": f"{pool} Bravo"}).json()["players"])
    assert bravo["league_status"] == "NHL" and bravo["id"] and "_id" not in bravo, "players with no status are shown as NHL"
    assert call("GET", admin, "verify", params={"limit": 501}).status_code == 422


def test_bulk_import_adds_valid_rows_skips_duplicates_and_reports_every_bad_row(admin, security_db):
    tag = "Bulk" + uuid.uuid4().hex[:6]
    rows = [
        {"name": f"{tag} Newbie", "position": "g", "team": "van", "date_of_birth": "2004-05-17", "jersey_number": 31, "notes": "from csv"},
        {"name": f"{tag} Newbie", "position": "G", "date_of_birth": "2004-05-17"},
        {"name": f"{tag} Newbie", "position": "C", "date_of_birth": "1999-01-02"},
        {"name": "   ", "position": "C", "date_of_birth": "2004-05-17"},
        {"name": f"{tag} NoBirthday", "position": "C"},
        {"name": f"{tag} Future", "position": "C", "date_of_birth": "2999-01-01"},
    ]
    try:
        body = call("POST", admin, "bulk-import", json={"rows": rows}).json()
        assert (body["received"], body["added"]) == (6, 2)
        assert body["skipped"] == [{"row": 2, "name": f"{tag} Newbie", "reason": "duplicate"}]
        assert [(e["row"], e.get("name")) for e in body["errors"]] == [(4, None), (5, f"{tag} NoBirthday"), (6, f"{tag} Future")]
        assert body["errors"][0]["error"] == "name is required" and "date_of_birth is required" in body["errors"][1]["error"]
        stored = security_db.players.find_one({"name": f"{tag} Newbie", "date_of_birth": "2004-05-17"})
        assert (stored["position"], stored["player_type"], stored["team"], stored["jersey_number"], stored["source"], stored["notes"]) == ("G", "goalie", "VAN", 31, "admin_bulk_csv", "from csv")
        assert stored["birth_date"] == "2004-05-17" and 950_000_000 <= stored["nhl_id"] < 1_000_000_000 and stored["league_status"] == "NHL"
        assert security_db.players.count_documents({"name": f"{tag} Newbie"}) == 2, "a different birth date is a different player"
        again = call("POST", admin, "bulk-import", json={"rows": rows[:1], "skip_duplicates": False}).json()
        assert again["added"] == 1 and again["skipped"] == []
        assert security_db.players.count_documents({"name": f"{tag} Newbie", "date_of_birth": "2004-05-17"}) == 2
    finally:
        security_db.players.delete_many({"name": {"$regex": f"^{tag}"}})


@pytest.fixture()
def rostered(security_db, security_users):
    owner, co_owner = security_users(), security_users()
    player = str(security_db.players.insert_one({"name": "Notice Target", "position": "C", "injury_status": "healthy", "league_status": "NHL"}).inserted_id)
    league = str(ObjectId())
    team = security_db.teams.insert_one({"league_id": league, "name": "Notified FC", "owner_id": owner["id"], "co_owner_ids": [co_owner["id"], ""], "roster": [player]}).inserted_id
    yield {"player": player, "owner": owner, "co_owner": co_owner, "league": league}
    security_db.teams.delete_one({"_id": team})
    security_db.players.delete_one({"_id": ObjectId(player)})
    security_db.notifications.delete_many({"reason.player_id": player})


def notices(db, player):
    return list(db.notifications.find({"reason.player_id": player}))


def test_a_manual_status_change_notifies_the_owner_and_co_owners_and_can_update_the_player(admin, security_db, rostered):
    player = rostered["player"]
    body = call("POST", admin, f"{player}/status-change", json={"change_kind": "injured", "detail_message": "Upper body, week to week", "update_player_doc": True, "new_injury_status": "IR"}).json()
    assert body == {"player_id": player, "change_kind": "injured", "notifications_sent": 2}
    assert security_db.players.find_one({"_id": ObjectId(player)})["injury_status"] == "IR"
    rows = notices(security_db, player)
    assert sorted(r["user_id"] for r in rows) == sorted([rostered["owner"]["id"], rostered["co_owner"]["id"]])
    assert all("Upper body, week to week" in r["message"] and r["reason"]["team_name"] == "Notified FC" and r["link"] == f"/players/{player}" for r in rows)
    assert call("POST", admin, f"{player}/status-change", json={"change_kind": "exploded"}).status_code == 422
    quiet = call("POST", admin, f"{ObjectId()}/status-change", json={"change_kind": "recovered"}).json()
    assert quiet["notifications_sent"] == 0
    assert call("POST", admin, "not-an-id/status-change", json={"change_kind": "recovered", "update_player_doc": True, "new_injury_status": "x"}).json()["notifications_sent"] == 0


def test_diff_sync_writes_only_changed_fields_and_notifies_for_injury_and_league_transitions(admin, security_db, rostered):
    player = rostered["player"]
    unchanged = call("POST", admin, f"{player}/diff-sync", json={"fields": {"injury_status": "healthy"}}).json()
    assert unchanged == {"updated": False, "notifications_sent": 0, "reason": "no_change"}
    assert call("POST", admin, f"{ObjectId()}/diff-sync", json={"fields": {"x": 1}}).json()["reason"] == "not_found"
    assert call("POST", admin, "nope/diff-sync", json={"fields": {"x": 1}}).json()["reason"] == "bad_player_id"

    hurt = call("POST", admin, f"{player}/diff-sync", json={"fields": {"injury_status": "IR", "jersey_number": 97}}).json()
    assert hurt["updated"] and hurt["transitions"] == ["injured"] and hurt["notifications_sent"] == 2 and set(hurt["diff_keys"]) == {"injury_status", "jersey_number"}
    assert security_db.players.find_one({"_id": ObjectId(player)})["jersey_number"] == 97
    worse = call("POST", admin, f"{player}/diff-sync", json={"fields": {"injury_status": "LTIR"}}).json()
    assert worse["transitions"] == ["injury_status_changed"]
    back = call("POST", admin, f"{player}/diff-sync", json={"fields": {"injury_status": "healthy"}}).json()
    assert back["transitions"] == ["recovered"]
    down = call("POST", admin, f"{player}/diff-sync", json={"fields": {"league_status": "AHL"}}).json()
    assert down["transitions"] == ["sent_down"] and down["notifications_sent"] == 2
    up = call("POST", admin, f"{player}/diff-sync", json={"fields": {"league_status": "NHL"}}).json()
    assert up["transitions"] == ["called_up"]
    messages = {r["message"] for r in notices(security_db, player)}
    assert any("Status: IR" in m for m in messages) and any("Now playing in AHL" in m for m in messages)


def test_ordinary_users_cannot_browse_import_or_change_players(security_users, rostered):
    user = security_users()
    player = rostered["player"]
    codes = [call("GET", user["headers"], "verify").status_code, call("POST", user["headers"], "bulk-import", json={"rows": []}).status_code,
             call("POST", user["headers"], f"{player}/status-change", json={"change_kind": "injured"}).status_code, call("POST", user["headers"], f"{player}/diff-sync", json={"fields": {"a": 1}}).status_code]
    assert codes == [403] * 4
