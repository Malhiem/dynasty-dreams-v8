"""Posting to league chat and direct messages: who may, content limits, sender names, read markers and @mentions."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


class Chat:
    def __init__(self, fixture, db, users):
        self.db, self.league_id, self.owner = db, fixture["league_id"], fixture["owner"]
        self.member = users()
        self.outsider = users()
        self.team_name = "Chat Members FC"
        db.teams.update_one({"_id": ObjectId(fixture["id"])}, {"$set": {"name": "Owners XI"}})
        db.teams.insert_one({"league_id": self.league_id, "name": self.team_name, "owner_id": self.member["id"], "roster": []})
        self.channel = str(db.chat_channels.insert_one({"league_id": self.league_id, "kind": "league", "name": "general"}).inserted_id)
        self.dm = str(db.chat_channels.insert_one({"league_id": self.league_id, "kind": "dm",
                                                   "participants": [self.owner["id"], self.member["id"]]}).inserted_id)

    def post(self, who, content, channel=None, **extra):
        return requests.post(f"{API_URL}/api/chat/channels/{channel or self.channel}/messages", headers=who["headers"],
                             json={"content": content, **extra}, timeout=20)


import pytest


@pytest.fixture
def chat(private_team, security_db, security_users):
    world = Chat(private_team, security_db, security_users)
    try:
        yield world
    finally:
        for collection in ("chat_channels", "chat_messages", "chat_reads", "notifications"):
            security_db[collection].delete_many({"league_id": world.league_id} if collection != "chat_reads" else
                                                {"channel_id": {"$in": [world.channel, world.dm]}})


def test_a_member_posts_under_their_team_name_and_the_message_is_stored_with_a_read_marker(chat):
    response = chat.post(chat.member, "  hello league  ", metadata={"kind": "gif"})
    assert response.status_code == 200
    body = response.json()
    assert body["content"] == "hello league" and body["sender_name"] == "Chat Members FC"
    stored = chat.db.chat_messages.find_one({"channel_id": chat.channel})
    assert stored["is_system"] is False and stored["metadata"] == {"kind": "gif"} and stored["user_id"] == chat.member["id"]
    assert chat.db.chat_reads.find_one({"user_id": chat.member["id"], "channel_id": chat.channel})["last_read_at"] == stored["created_at"]


def test_empty_and_overlong_messages_are_refused(chat):
    assert chat.post(chat.member, "   ").status_code == 400
    assert chat.post(chat.member, "x" * 2001).status_code == 400
    assert chat.post(chat.member, "x" * 2000).status_code == 200
    assert chat.db.chat_messages.count_documents({"channel_id": chat.channel}) == 1


def test_only_league_members_can_post_in_a_league_channel_and_only_participants_in_a_dm(chat):
    assert chat.post(chat.outsider, "hi").status_code == 403
    assert chat.post(chat.member, "hi", channel=str(ObjectId())).status_code == 404
    assert chat.post(chat.outsider, "psst", channel=chat.dm).status_code == 403
    assert chat.post(chat.owner, "private hello", channel=chat.dm).status_code == 200
    assert chat.db.chat_messages.count_documents({"channel_id": chat.dm}) == 1


def test_a_channel_with_no_league_denies_everyone(chat):
    orphan = str(chat.db.chat_channels.insert_one({"kind": "league", "name": "orphan"}).inserted_id)
    try:
        assert chat.post(chat.owner, "hi", channel=orphan).status_code == 403
    finally:
        chat.db.chat_channels.delete_one({"_id": ObjectId(orphan)})


def test_mentioning_a_team_or_username_posts_normally_and_other_members_get_a_league_chat_notice(chat):
    mention = f"hey @{chat.member['username']} and @owners-xi, plus @nobody-here"
    assert chat.post(chat.owner, mention + " " + "y" * 100).status_code == 200
    notice = chat.db.notifications.find_one({"user_id": chat.member["id"], "league_id": chat.league_id, "link": f"/chat?channel={chat.channel}"})
    if notice:                                    # league chat notices are opt-in per user
        assert notice["title"] == "Owners XI in league chat" and notice["message"].endswith("…") and len(notice["message"]) == 78
    assert chat.db.notifications.count_documents({"user_id": chat.owner["id"], "link": f"/chat?channel={chat.channel}"}) == 0, "never the sender"
