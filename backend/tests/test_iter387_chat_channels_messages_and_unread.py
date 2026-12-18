"""League chat: who may create, delete and archive channels, what posting enforces, and what the unread badge counts."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, user, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=user["headers"], timeout=20, **kw)


@pytest.fixture()
def chat(private_team, security_users, security_db):
    """A league with its commissioner (who owns a team) and one ordinary manager."""
    league_id = private_team["league_id"]
    security_db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"name": f"Hockey Chatters {uuid.uuid4().hex[:6]}"}})
    manager = security_users()
    team = security_db.teams.insert_one({"league_id": league_id, "name": "Chatty Cats", "owner_id": manager["id"], "owner_name": manager["username"], "roster": []}).inserted_id
    owner = private_team["owner"]
    yield {"league_id": league_id, "owner": owner, "manager": manager, "stranger": security_users(), "owner_team": private_team["id"], "manager_team": str(team)}
    ids = [str(c["_id"]) for c in security_db.chat_channels.find({"league_id": league_id})]
    security_db.chat_messages.delete_many({"channel_id": {"$in": ids}})
    security_db.chat_channels.delete_many({"league_id": league_id})
    for coll in (security_db.chat_reads, security_db.chat_mutes, security_db.chat_archives):
        coll.delete_many({"channel_id": {"$in": ids}})


def first_default_channel(chat):
    listing = call("GET", f"/chat/channels?league_id={chat['league_id']}", chat["manager"]).json()
    rows = listing["channels"] if isinstance(listing, dict) else listing
    return next(c for c in rows if c.get("kind") == "channel" and c.get("is_default"))


def test_only_a_commissioner_creates_channels_with_clean_unique_names_and_a_cap_of_twelve(chat, security_db):
    owner, manager, league_id = chat["owner"], chat["manager"], chat["league_id"]
    assert call("POST", "/chat/channels", owner, json={"league_id": league_id}).json()["detail"] == "league_id and name required"
    assert call("POST", "/chat/channels", owner, json={"league_id": league_id, "name": "x" * 33}).json()["detail"].startswith("Channel name too long")
    assert call("POST", "/chat/channels", manager, json={"league_id": league_id, "name": "banter"}).status_code == 403
    made = call("POST", "/chat/channels", owner, json={"league_id": league_id, "name": "  Waiver Wire Talk "})
    assert made.status_code == 200 and made.json()["name"] == "waiver-wire-talk" and made.json()["is_default"] is False
    assert call("POST", "/chat/channels", owner, json={"league_id": league_id, "name": "waiver wire talk"}).json()["detail"] == "Channel 'waiver-wire-talk' already exists"
    existing = security_db.chat_channels.count_documents({"league_id": league_id, "kind": "channel"})
    for n in range(12 - existing):
        assert call("POST", "/chat/channels", owner, json={"league_id": league_id, "name": f"extra-{n}"}).status_code == 200
    capped = call("POST", "/chat/channels", owner, json={"league_id": league_id, "name": "one-too-many"})
    assert capped.status_code == 400 and "maximum of 12" in capped.json()["detail"]


def test_channels_can_be_deleted_by_commissioners_only_and_never_defaults_or_dms(chat, security_db):
    owner, manager, league_id = chat["owner"], chat["manager"], chat["league_id"]
    default = first_default_channel(chat)
    assert call("DELETE", f"/chat/channels/{default['_id']}", owner).json()["detail"] == "Default channels can't be deleted"
    custom = call("POST", "/chat/channels", owner, json={"league_id": league_id, "name": "disposable"}).json()["_id"]
    call("POST", f"/chat/channels/{custom}/messages", manager, json={"content": "bye"})
    call("POST", f"/chat/channels/{custom}/mute", manager, json={"duration": "1h"})
    assert call("DELETE", f"/chat/channels/{custom}", manager).status_code == 403
    assert call("DELETE", f"/chat/channels/{custom}", chat["stranger"]).status_code == 403
    assert call("DELETE", f"/chat/channels/{custom}", owner).json() == {"deleted": custom}
    assert security_db.chat_messages.count_documents({"channel_id": custom}) == 0 and security_db.chat_mutes.count_documents({"channel_id": custom}) == 0
    assert call("DELETE", f"/chat/channels/{custom}", owner).status_code == 404
    dm = str(security_db.chat_channels.insert_one({"league_id": league_id, "kind": "dm", "name": "dm", "participants": [owner["id"], manager["id"]]}).inserted_id)
    assert call("DELETE", f"/chat/channels/{dm}", owner).json()["detail"] == "DMs can't be deleted"


def test_a_group_thread_needs_three_teams_in_a_league_the_caller_belongs_to_including_their_own(chat):
    owner, stranger, league_id = chat["owner"], chat["stranger"], chat["league_id"]
    teams = [chat["owner_team"], chat["manager_team"], "third"]
    assert call("POST", "/chat/group-dm", owner, json={"league_id": league_id, "team_ids": teams[:2]}).status_code == 400
    assert call("POST", "/chat/group-dm", owner, json={"team_ids": teams}).status_code == 400
    assert call("POST", "/chat/group-dm", stranger, json={"league_id": league_id, "team_ids": teams}).status_code == 403
    left_out = call("POST", "/chat/group-dm", owner, json={"league_id": league_id, "team_ids": [chat["manager_team"], "second", "third"]})
    assert left_out.status_code == 403 and left_out.json()["detail"] == "You must include your own team in the group DM"


def test_posting_checks_membership_and_length_names_the_sender_by_team_and_records_the_read(chat, security_db):
    manager, stranger = chat["manager"], chat["stranger"]
    channel = first_default_channel(chat)["_id"]
    assert call("POST", f"/chat/channels/{channel}/messages", stranger, json={"content": "hi"}).status_code == 403
    assert call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": "   "}).json()["detail"] == "Message empty"
    assert call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": "x" * 2001}).json()["detail"].startswith("Message too long")
    posted = call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": f" hello @{chat['owner']['username']} ", "metadata": {"kind": "demo"}})
    assert posted.status_code == 200 and posted.json()["content"] == f"hello @{chat['owner']['username']}" and posted.json()["sender_name"] == "Chatty Cats"
    assert posted.json()["is_system"] is False and posted.json()["metadata"] == {"kind": "demo"}
    assert security_db.chat_reads.count_documents({"user_id": manager["id"], "channel_id": channel}) == 1
    assert call("GET", f"/chat/channels/{channel}/messages", stranger).status_code == 403
    assert [m["content"] for m in call("GET", f"/chat/channels/{channel}/messages?limit=5", chat["owner"]).json()["messages"]] == [posted.json()["content"]]


def test_the_unread_badge_counts_other_peoples_messages_and_respects_read_marks_mutes_and_archives(chat, security_db):
    owner, manager, stranger, league_id = chat["owner"], chat["manager"], chat["stranger"], chat["league_id"]
    channel = first_default_channel(chat)["_id"]
    call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": "my own"})
    for text in ("one", "two", "three"):
        call("POST", f"/chat/channels/{channel}/messages", owner, json={"content": text})

    def unread(user, **params):
        return call("GET", "/chat/unread", user, params=params).json()

    assert unread(manager)["by_channel"][channel] == 3 and unread(manager)["unread"] >= 3
    assert unread(manager, league_id=league_id)["by_channel"][channel] == 3
    assert unread(stranger) == {"unread": 0, "by_channel": {}} and unread(stranger, league_id=league_id) == {"unread": 0, "by_channel": {}}
    assert unread(manager, league_id=str(ObjectId())) == {"unread": 0, "by_channel": {}}

    assert call("POST", f"/chat/channels/{channel}/mute", manager, json={"duration": "forever"}).status_code == 400
    muted = call("POST", f"/chat/channels/{channel}/mute", manager, json={"duration": "1h"}).json()
    assert muted["muted"] is True and muted["mute_until"] and unread(manager)["by_channel"][channel] == 0
    security_db.chat_mutes.update_one({"channel_id": channel, "user_id": manager["id"]}, {"$set": {"mute_until": datetime.now(timezone.utc) - timedelta(minutes=5)}})
    assert unread(manager)["by_channel"][channel] == 3, "an expired mute no longer hides messages"
    assert call("POST", f"/chat/channels/{channel}/mute", manager, json={"duration": "indefinite"}).json()["mute_until"] is None
    assert unread(manager)["by_channel"][channel] == 0
    assert call("POST", f"/chat/channels/{channel}/mute", manager, json={"duration": None}).json() == {"channel_id": channel, "muted": False, "mute_until": None}
    assert call("POST", f"/chat/channels/{channel}/mute", stranger, json={"duration": "1h"}).status_code == 403

    assert call("POST", f"/chat/channels/{channel}/archive", manager).json() == {"archived": True, "channel_id": channel}
    call("POST", f"/chat/channels/{channel}/archive", manager)
    assert security_db.chat_archives.count_documents({"user_id": manager["id"], "channel_id": channel}) == 1
    assert channel not in unread(manager)["by_channel"]
    assert call("POST", f"/chat/channels/{channel}/archive", stranger).status_code == 403
    assert call("DELETE", f"/chat/channels/{channel}/archive", manager).json() == {"archived": False, "channel_id": channel}
    assert unread(manager)["by_channel"][channel] == 3 and unread(owner)["by_channel"][channel] == 0, "posting marks the sender as caught up"

    marked = call("POST", f"/chat/channels/{channel}/mark-read", manager).json()
    assert marked["channel_id"] == channel and marked["last_read_at"] and unread(manager)["by_channel"][channel] == 0
    assert call("POST", f"/chat/channels/{channel}/mark-read", stranger).status_code == 403
    assert call("POST", f"/chat/channels/{'0' * 24}/mark-read", manager).status_code == 404
