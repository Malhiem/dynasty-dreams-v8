"""A chat message that hits a banned word is still posted but queued for a moderator; @mentions never block a post."""
import os
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from tests.test_iter387_chat_channels_messages_and_unread import call, chat, first_default_channel  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture
def banned_word(security_db):
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    word = f"zzbanned{uuid.uuid4().hex[:8]}"
    added = requests.post(f"{API_URL}/api/admin/platform/keyword-filters", headers=headers, json={"word": word, "severity": "high"}, timeout=20).json()
    yield word
    requests.delete(f"{API_URL}/api/admin/platform/keyword-filters/{added['filter_id']}", headers=headers, timeout=20)
    security_db.moderation_queue.delete_many({"matched_word": word})


def test_a_message_with_a_banned_word_is_posted_and_queued_for_a_moderator(chat, banned_word, security_db):
    manager, channel = chat["manager"], first_default_channel(chat)["_id"]
    posted = call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": f"well that is {banned_word.upper()} nonsense"})
    assert posted.status_code == 200 and posted.json()["content"].startswith("well that is")
    queued = security_db.moderation_queue.find_one({"matched_word": banned_word})
    assert queued["source"] == "chat" and queued["severity"] == "high" and queued["status"] == "pending" and queued["author_id"] == manager["id"]
    assert queued["context"]["channel_id"] == channel and queued["context"]["league_id"] == chat["league_id"] and queued["context"]["message_id"] == posted.json()["_id"]
    clean = call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": "all good here"})
    assert clean.status_code == 200 and security_db.moderation_queue.count_documents({"matched_word": banned_word}) == 1


def test_mentioning_managers_by_username_team_name_or_nobody_posts_the_message_normally(chat, security_db):
    owner, manager, channel = chat["owner"], chat["manager"], first_default_channel(chat)["_id"]
    texts = (f"hey @{owner['username']} look", "ping @chatty-cats and @nobody-at-all", f"@{manager['username']} talking to myself")
    for text in texts:
        posted = call("POST", f"/chat/channels/{channel}/messages", manager, json={"content": text})
        assert posted.status_code == 200 and posted.json()["content"] == text
    assert security_db.chat_messages.count_documents({"channel_id": channel, "content": {"$in": list(texts)}}) == 3
