"""Slot invites: the commissioner mints them under rules, and acceptance keeps one owner per team, honours email locks and expiry, and can be revoked until used."""
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, user=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=(user or {}).get("headers"), timeout=20, **kw)


@pytest.fixture()
def slots(private_team, security_users, security_db):
    league = private_team["league_id"]
    security_db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(private_team["id"])}})
    vacant = str(security_db.teams.insert_one({"league_id": league, "name": "Vacant", "roster": [], "is_pending": True}).inserted_id)
    yield {"league": league, "commissioner": private_team["owner"], "owned": private_team["id"], "vacant": vacant, "users": security_users}
    security_db.team_invites.delete_many({"league_id": league})


def mint(slots, team, **body):
    return call("POST", f"/leagues/{slots['league']}/teams/{team}/invites", slots["commissioner"], json=body)


def test_invites_follow_the_slot_rules_and_only_the_commissioner_mints_them(slots):
    manager = slots["users"]()
    assert call("POST", f"/leagues/{slots['league']}/teams/{slots['vacant']}/invites", manager, json={}).status_code == 403
    assert call("POST", f"/leagues/{ObjectId()}/teams/{slots['vacant']}/invites", slots["commissioner"], json={}).status_code in (403, 404)
    assert mint(slots, str(ObjectId())).json()["detail"] == "Team not found in league"
    assert "already has an owner" in mint(slots, slots["owned"]).json()["detail"]
    assert "no primary owner" in mint(slots, slots["vacant"], role="co_owner").json()["detail"]
    assert mint(slots, slots["vacant"], role="captain").status_code == 422 and mint(slots, slots["vacant"], expires_in_days=0).status_code == 422 and mint(slots, slots["vacant"], expires_in_days=999).status_code == 422
    made = mint(slots, slots["vacant"], email="  Claimer@Example.COM ")
    assert made.status_code == 200 and made.json()["token"] and made.json()["email"] == "claimer@example.com"
    assert mint(slots, slots["owned"], role="co_owner").status_code == 200


def test_accepting_needs_a_live_invite_the_right_account_and_a_free_slot(slots, security_db):
    claimer, outsider = slots["users"](), slots["users"]()
    token = mint(slots, slots["vacant"], email=claimer["email"].upper()).json()["token"]
    preview = call("GET", f"/team-invites/{token}/preview").json()
    assert preview["status"] == "pending" and preview["team_name"] == "Vacant" and preview["email_lock"] == claimer["email"] and preview["role"] == "owner"
    assert call("GET", "/team-invites/nope/preview").status_code == 404 and call("POST", "/team-invites/nope/accept", claimer).status_code == 404
    locked = call("POST", f"/team-invites/{token}/accept", outsider)
    assert locked.status_code == 403 and "locked to" in locked.json()["detail"]
    assert security_db.teams.find_one({"_id": ObjectId(slots["vacant"])}).get("owner_id") is None
    joined = call("POST", f"/team-invites/{token}/accept", claimer)
    assert joined.status_code == 200 and joined.json()["role"] == "owner" and joined.json()["team_name"] == "Vacant"
    team = security_db.teams.find_one({"_id": ObjectId(slots["vacant"])})
    assert team["owner_id"] == claimer["id"] and team["is_pending"] is False
    again = call("POST", f"/team-invites/{token}/accept", claimer)
    assert again.status_code == 400 and again.json()["detail"] == "Invite is accepted"
    assert call("DELETE", f"/team-invites/{ObjectId()}", slots["commissioner"]).status_code == 404


def test_a_second_owner_invite_cannot_take_an_owned_team_and_co_owners_join_once_and_not_as_owner(slots, security_db):
    owner, co, other = slots["users"](), slots["users"](), slots["users"]()
    first = mint(slots, slots["vacant"]).json()["token"]
    second = mint(slots, slots["vacant"]).json()["token"]
    assert call("POST", f"/team-invites/{first}/accept", owner).status_code == 200
    blocked = call("POST", f"/team-invites/{second}/accept", other)
    assert blocked.status_code == 400 and blocked.json()["detail"] == "Team already has an owner"
    co_token = mint(slots, slots["vacant"], role="co_owner").json()["token"]
    refused_owner = call("POST", f"/team-invites/{co_token}/accept", owner)
    assert refused_owner.status_code == 400 and "already the primary owner" in refused_owner.json()["detail"]
    joined = call("POST", f"/team-invites/{co_token}/accept", co)
    assert joined.status_code == 200 and joined.json()["co_owner_ids"] == [co["id"]]
    again = mint(slots, slots["vacant"], role="co_owner").json()["token"]
    dup = call("POST", f"/team-invites/{again}/accept", co)
    assert dup.status_code == 400 and "already a co-owner" in dup.json()["detail"]


def test_expired_revoked_and_orphaned_invites_cannot_be_accepted_and_the_commissioner_manages_the_list(slots, security_db):
    claimer, manager = slots["users"](), slots["users"]()
    pending = mint(slots, slots["vacant"]).json()
    expired = mint(slots, slots["vacant"]).json()
    security_db.team_invites.update_one({"token": expired["token"]}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(days=1)}})
    assert call("GET", f"/team-invites/{expired['token']}/preview").json()["status"] == "expired"
    assert call("POST", f"/team-invites/{expired['token']}/accept", claimer).json()["detail"] == "Invite is expired"
    assert call("DELETE", f"/team-invites/{pending['id']}", manager).status_code == 403
    assert call("DELETE", f"/team-invites/{pending['id']}", slots["commissioner"]).json() == {"id": pending["id"], "status": "revoked"}
    assert call("POST", f"/team-invites/{pending['token']}/accept", claimer).json()["detail"] == "Invite is revoked"
    visible = call("GET", f"/leagues/{slots['league']}/team-invites", slots["commissioner"]).json()
    assert [i["id"] for i in visible["invites"]] == [expired["id"]] and visible["count"] == 1
    everything = call("GET", f"/leagues/{slots['league']}/team-invites?include_revoked=true", slots["commissioner"]).json()
    assert {i["id"] for i in everything["invites"]} == {pending["id"], expired["id"]}
    assert call("GET", f"/leagues/{slots['league']}/team-invites?team_id={slots['owned']}", slots["commissioner"]).json()["invites"] == []
    assert call("GET", f"/leagues/{slots['league']}/team-invites", manager).status_code == 403
    orphan = mint(slots, slots["vacant"]).json()
    security_db.teams.delete_one({"_id": ObjectId(slots["vacant"])})
    assert call("GET", f"/team-invites/{orphan['token']}/preview").json()["team_name"] is None
    assert call("POST", f"/team-invites/{orphan['token']}/accept", claimer).json()["detail"] == "Team no longer exists"


def test_an_accepted_invite_cannot_be_revoked(slots, security_db):
    claimer = slots["users"]()
    invite = mint(slots, slots["vacant"]).json()
    assert call("POST", f"/team-invites/{invite['token']}/accept", claimer).status_code == 200
    gone = call("DELETE", f"/team-invites/{invite['id']}", slots["commissioner"])
    assert gone.status_code == 400 and gone.json()["detail"] == "Invite already accepted"
    listed = call("GET", f"/leagues/{slots['league']}/team-invites?include_used=true", slots["commissioner"]).json()
    assert [i["id"] for i in listed["invites"]] == [invite["id"]]
