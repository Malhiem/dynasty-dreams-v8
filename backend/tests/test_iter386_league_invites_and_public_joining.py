"""Joining a league by invite code or from the public list, and how the commissioner shares an invite."""
import uuid

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, user=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=(user or {}).get("headers"), timeout=20, **kw)


def public_league(security_db, owner, **extra):
    doc = {"name": f"TEST_public_{uuid.uuid4().hex[:8]}", "sport": "nhl", "format": "redraft", "max_teams": 4, "current_teams": 1,
           "is_private": False, "commissioner_id": owner["id"], "commissioner_name": owner["username"], **extra}
    return str(security_db.leagues.insert_one(doc).inserted_id)


def test_a_member_gets_a_stable_invite_link_and_qr_and_a_new_user_can_join_with_the_code(private_team, security_users, security_db):
    owner, league_id = private_team["owner"], private_team["league_id"]
    first = call("GET", f"/leagues/{league_id}/invite", owner).json()
    second = call("GET", f"/leagues/{league_id}/invite", owner).json()
    assert first["invite_code"] == second["invite_code"] and first["invite_url"].endswith(f"/join/{first['invite_code']}") and first["qr_code_base64"]
    qr = call("GET", f"/leagues/{league_id}/invite/qr", owner)
    assert qr.status_code == 200 and qr.headers["content-type"] == "image/png" and qr.content[:4] == b"\x89PNG"
    assert call("GET", f"/leagues/{'0' * 24}/invite", owner).status_code in (403, 404)

    joiner = security_users()
    assert call("POST", "/leagues/join-by-invite", joiner, json={"invite_code": "not-a-real-code", "team_name": "Nope"}).json()["detail"] == "Invalid invite code"
    joined = call("POST", "/leagues/join-by-invite", joiner, json={"invite_code": first["invite_code"], "team_name": "Newcomers"})
    assert joined.status_code == 200 and joined.json()["league_id"] == league_id
    team = security_db.teams.find_one({"_id": ObjectId(joined.json()["team_id"])})
    assert team["owner_id"] == joiner["id"] and team["roster"] == [] and team["name"] == "Newcomers"
    assert security_db.leagues.find_one({"_id": ObjectId(league_id)})["current_teams"] >= 1
    again = call("POST", "/leagues/join-by-invite", joiner, json={"invite_code": first["invite_code"], "team_name": "Twice"})
    assert again.status_code == 400 and again.json()["detail"] == "You already have a team in this league"
    assert call("GET", f"/leagues/{league_id}/invite/qr", joiner).status_code == 200


def test_a_full_league_refuses_new_members_by_code_and_from_the_public_list(security_users, security_db):
    owner, joiner = security_users(), security_users()
    full = public_league(security_db, owner, max_teams=2, current_teams=2, invite_code=f"full{uuid.uuid4().hex[:8]}")
    try:
        by_code = call("POST", "/leagues/join-by-invite", joiner, json={"invite_code": security_db.leagues.find_one({"_id": ObjectId(full)})["invite_code"], "team_name": "Late"})
        assert by_code.status_code == 400 and by_code.json()["detail"] == "League is full"
        listed = call("POST", f"/leagues/{full}/join-public", joiner, json={"team_name": "Late"})
        assert listed.status_code == 400 and listed.json()["detail"] == "League is full"
        assert security_db.teams.count_documents({"league_id": full}) == 0
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(full)})


def test_public_leagues_are_discoverable_with_filters_and_marked_when_the_caller_already_belongs(private_team, security_users, security_db):
    owner, member = security_users(), security_users()
    tag = uuid.uuid4().hex[:8]
    open_league = public_league(security_db, owner, name=f"TEST_Findable_{tag}", sport="nhl", format="dynasty", max_teams=6, current_teams=2)
    other_sport = public_league(security_db, owner, name=f"TEST_Findable_{tag}_nfl", sport="nfl", format="redraft")
    try:
        found = call("GET", f"/public-leagues?q=findable_{tag}", member).json()
        by_name = {row["name"]: row for row in found["leagues"]}
        assert set(by_name) == {f"TEST_Findable_{tag}", f"TEST_Findable_{tag}_nfl"} and found["total"] == 2
        assert by_name[f"TEST_Findable_{tag}"]["open_spots"] == 4 and by_name[f"TEST_Findable_{tag}"]["is_full"] is False and by_name[f"TEST_Findable_{tag}"]["already_member"] is False
        assert [r["id"] for r in call("GET", f"/public-leagues?q=findable_{tag}&sport=nfl", member).json()["leagues"]] == [other_sport]
        assert [r["id"] for r in call("GET", f"/public-leagues?q=findable_{tag}&format=dynasty").json()["leagues"]] == [open_league]
        assert private_team["league_id"] not in {r["id"] for r in call("GET", "/public-leagues", member).json()["leagues"]}, "private leagues are never listed"
        joined = call("POST", f"/leagues/{open_league}/join-public", member, json={"team_name": "  Joiners  "})
        assert joined.status_code == 200 and security_db.teams.find_one({"_id": ObjectId(joined.json()["team_id"])})["name"] == "Joiners"
        assert security_db.leagues.find_one({"_id": ObjectId(open_league)})["current_teams"] == 3
        mine = {r["id"]: r for r in call("GET", f"/public-leagues?q=findable_{tag}", member).json()["leagues"]}
        assert mine[open_league]["already_member"] is True and mine[other_sport]["already_member"] is False
        assert call("POST", f"/leagues/{open_league}/join-public", member, json={"team_name": "Dup"}).json()["detail"] == "You already have a team in this league"
    finally:
        security_db.teams.delete_many({"league_id": {"$in": [open_league, other_sport]}})
        security_db.leagues.delete_many({"_id": {"$in": [ObjectId(open_league), ObjectId(other_sport)]}})


def test_a_private_or_missing_league_cannot_be_joined_from_the_public_route(private_team, security_users, security_db):
    stranger = security_users()
    refused = call("POST", f"/leagues/{private_team['league_id']}/join-public", stranger, json={"team_name": "Sneak"})
    assert refused.status_code == 403 and "invite only" in refused.json()["detail"]
    assert call("POST", f"/leagues/{'0' * 24}/join-public", stranger, json={"team_name": "Ghost"}).status_code == 404
    assert security_db.teams.count_documents({"league_id": private_team["league_id"], "owner_id": stranger["id"]}) == 0


def test_only_the_commissioner_sends_email_invites_and_each_address_is_recorded_once(private_team, security_users, security_db):
    owner, league_id = private_team["owner"], private_team["league_id"]
    call("GET", f"/leagues/{league_id}/invite", owner)
    member = security_users()
    assert call("POST", f"/leagues/{league_id}/invite/email", member, json={"league_id": league_id, "emails": ["a@example.com"]}).status_code in (403, 404)
    mail = f"Friend_{uuid.uuid4().hex[:6]}@Example.com"
    try:
        sent = call("POST", f"/leagues/{league_id}/invite/email", owner, json={"league_id": league_id, "emails": [mail, mail]})
        assert sent.status_code == 200 and sent.json()["message"] == "Invites processed for 2 email(s)"
        body = sent.json()
        assert body["sent"] + body["mocked"] + body["errors"] == 2 and body["invite_url"].startswith("http")
        rows = list(security_db.league_invites.find({"league_id": league_id}))
        assert [r["email"] for r in rows] == [mail.lower()] and rows[0]["invited_by"] == owner["id"] and rows[0]["invite_url"] == body["invite_url"]
    finally:
        security_db.league_invites.delete_many({"league_id": league_id})
