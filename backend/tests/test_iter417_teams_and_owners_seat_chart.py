"""The commissioner's Teams & Owners chart: every seat shown, who holds it, the invite status and the pending invite tally."""
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def chart(user, league):
    return requests.get(f"{API_URL}/api/leagues/{league}/pending-team-invites", headers=user["headers"], timeout=30)


def test_the_chart_fills_every_seat_and_derives_abbreviations_owners_and_invite_status(private_team, security_users, security_db):
    league, owner, manager = private_team["league_id"], private_team["owner"], security_users()
    mine = private_team["id"]
    security_db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(mine)}})
    security_db.teams.update_one({"_id": ObjectId(mine)}, {"$set": {"name": "Toronto Maple Leafs", "draft_position": 1}})
    def seat(name, position, **fields):
        return str(security_db.teams.insert_one({"league_id": league, "name": name, "draft_position": position, "owner_id": None, "roster": [], **fields}).inserted_id)
    wings = seat("Detroit Red-Wings", 2, invite_email="Wings@Example.com")
    bruins = seat("Bruins", 3, invite_email="bruins@example.com")
    custom = seat("Whatever", 4, logo_abbr_override="abcde")
    held = seat("Held", 5, owner_id=manager["id"], owner_name=manager["username"], invite_email="held@example.com")
    nameless = seat(None, 7)
    security_db.league_invites.insert_one({"league_id": league, "email": "wings@example.com", "status": "opened", "sent_at": "2026-12-01T00:00:00+00:00"})
    now = datetime.now(timezone.utc)
    for team, expires, used, revoked in ((wings, now + timedelta(days=1), None, None), (wings, (now + timedelta(days=2)).replace(tzinfo=None), None, None),
                                         (wings, now - timedelta(days=1), None, None), (wings, None, None, None),
                                         (bruins, now + timedelta(days=1), now, None), (bruins, now + timedelta(days=1), None, now)):
        security_db.team_invites.insert_one({"league_id": league, "team_id": team, "expires_at": expires, "used_at": used, "revoked_at": revoked})
    try:
        body = chart(owner, league).json()
        rows = {r["team_id"]: r for r in body["teams"]}
        assert body["league_id"] == league and body["league_name"].startswith("TEST_security_") and len(body["teams"]) == 8, "every seat up to max_teams is listed"
        assert [r["draft_position"] for r in body["teams"]] == sorted(r["draft_position"] for r in body["teams"]) and len({r["draft_position"] for r in body["teams"]}) == 8
        assert rows[mine]["abbreviation"] == "TML" and rows[mine]["owner_id"] == owner["id"] and rows[mine]["status"] == "accepted"
        assert rows[wings]["abbreviation"] == "DRW" and rows[wings]["status"] == "opened" and rows[wings]["sent_at"] == "2026-12-01T00:00:00+00:00" and rows[wings]["invite_email"] == "wings@example.com"
        assert rows[wings]["pending_invite_count"] == 3, "expired, used and revoked tokens are not counted"
        assert rows[bruins]["abbreviation"] == "BRU" and rows[bruins]["status"] == "pending" and rows[bruins]["pending_invite_count"] == 0
        assert rows[custom]["abbreviation"] == "ABCD" and rows[custom]["status"] == "no_email"
        assert rows[held]["status"] == "accepted" and rows[held]["owner_name"] == manager["username"]
        assert rows[nameless]["abbreviation"] is None and rows[nameless]["team_name"] is None
        auto = [r for r in body["teams"] if r["is_pending"] and r["team_id"] not in {mine, wings, bruins, custom, held, nameless}]
        assert len(auto) == 2 and {r["draft_position"] for r in auto} == {6, 8}
        assert chart(owner, league).json()["teams"].__len__() == 8, "a second look adds no more seats"
    finally:
        security_db.team_invites.delete_many({"league_id": league})
        security_db.league_invites.delete_many({"league_id": league})


def test_only_the_commissioner_sees_the_chart(private_team, security_users, security_db):
    league = private_team["league_id"]
    manager = security_users()
    security_db.teams.insert_one({"league_id": league, "name": "Member", "owner_id": manager["id"], "roster": []})
    refused = chart(manager, league)
    assert refused.status_code == 403
    assert chart(manager, str(ObjectId())).status_code in (403, 404)
