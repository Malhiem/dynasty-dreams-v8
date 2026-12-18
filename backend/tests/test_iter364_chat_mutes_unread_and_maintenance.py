"""Chat mutes and unread counts, the member list, system messages posted by other features, and the startup merge of duplicate channels."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from routes import chat as chat_routes
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from test_iter334_chat_posting import Chat, chat  # noqa: F401


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"chat_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def post(world, who, text, channel=None):
    assert world.post(who, text, channel).status_code == 200


def mute(world, who, duration, channel=None):
    return requests.post(f"{API_URL}/api/chat/channels/{channel or world.channel}/mute", json={"duration": duration}, headers=who["headers"], timeout=20)


def unread(world, who, **params):
    return requests.get(f"{API_URL}/api/chat/unread", headers=who["headers"], params=params, timeout=20).json()


def test_muting_hides_a_channels_unread_count_until_the_mute_ends_or_is_lifted(chat):
    chat.db.chat_channels.update_one({"_id": ObjectId(chat.channel)}, {"$set": {"kind": "channel"}})
    chat.db.chat_channels.update_one({"_id": ObjectId(chat.dm)}, {"$set": {"name": "Owners XI ↔ Chat Members FC"}})
    post(chat, chat.owner, "one")
    post(chat, chat.owner, "two")
    assert unread(chat, chat.member, league_id=chat.league_id) not in (None, {}), "the badge endpoint answers"
    assert mute(chat, chat.member, "yesterday").status_code == 400
    indefinite = mute(chat, chat.member, "indefinite").json()
    assert indefinite["muted"] is True and indefinite["mute_until"] is None
    channels = requests.get(f"{API_URL}/api/chat/channels", params={"league_id": chat.league_id}, headers=chat.member["headers"], timeout=20).json()["channels"]
    listed = next(c for c in channels if c["_id"] == chat.channel)
    assert listed["muted"] is True and listed["mute_until"] is None
    timed = mute(chat, chat.member, "1h").json()
    assert timed["mute_until"]
    listed = next(c for c in requests.get(f"{API_URL}/api/chat/channels", params={"league_id": chat.league_id}, headers=chat.member["headers"], timeout=20).json()["channels"] if c["_id"] == chat.channel)
    assert listed["muted"] is True and listed["mute_until"]
    chat.db.chat_mutes.update_one({"channel_id": chat.channel}, {"$set": {"mute_until": datetime.now(timezone.utc) - timedelta(minutes=1)}})
    expired = next(c for c in requests.get(f"{API_URL}/api/chat/channels", params={"league_id": chat.league_id}, headers=chat.member["headers"], timeout=20).json()["channels"] if c["_id"] == chat.channel)
    assert expired["muted"] is False and expired["unread"] >= 2
    chat.db.chat_mutes.update_one({"channel_id": chat.channel}, {"$set": {"mute_until": None}})
    muted_total = unread(chat, chat.member, league_id=chat.league_id)
    chat.db.chat_mutes.update_one({"channel_id": chat.channel}, {"$set": {"mute_until": datetime.now(timezone.utc) + timedelta(hours=1)}})
    assert unread(chat, chat.member, league_id=chat.league_id) == muted_total
    chat.db.chat_mutes.update_one({"channel_id": chat.channel}, {"$set": {"mute_until": datetime.now(timezone.utc) - timedelta(hours=1)}})
    assert mute(chat, chat.member, None).json() == {"channel_id": chat.channel, "muted": False, "mute_until": None}
    assert chat.db.chat_mutes.count_documents({"channel_id": chat.channel}) == 0
    assert mute(chat, chat.outsider, "1h").status_code == 403, "a stranger cannot pin a mute on another league's channel"


def test_the_member_list_shows_owner_names_but_never_email_addresses(chat):
    chat.db.teams.insert_one({"league_id": chat.league_id, "name": "Nameless", "owner_id": chat.member["id"], "roster": []})
    chat.db.teams.insert_one({"league_id": chat.league_id, "name": "Broken owner", "owner_id": "not-an-object-id", "roster": []})
    rows = requests.get(f"{API_URL}/api/chat/league/{chat.league_id}/members", headers=chat.owner["headers"], timeout=20)
    assert rows.status_code == 200
    body = rows.json()
    members = body if isinstance(body, list) else body.get("members", body)
    names = {m["team_name"]: m for m in members}
    assert {"Nameless", "Broken owner", "Chat Members FC"} <= set(names)
    assert "@" not in str(names["Nameless"].get("owner_name") or "") and "@" not in str(names["Broken owner"].get("owner_name") or "")
    assert requests.get(f"{API_URL}/api/chat/league/{chat.league_id}/members", headers=chat.outsider["headers"], timeout=20).status_code == 403


def test_other_features_can_post_system_messages_to_a_channel_or_a_direct_conversation():
    async def scenario(db):
        league = str(ObjectId())
        await chat_routes.post_system_message(db, league, "Trade processed")
        await chat_routes.post_system_message(db, league, "No such channel", channel_name="nowhere")
        team_a, team_b = str(ObjectId()), str(ObjectId())
        await chat_routes.post_system_message(db, league, "Rename", team_pair=[team_a, team_b], metadata={"kind": "rename"})
        general = await db.chat_channels.find_one({"league_id": league, "name": "general"})
        rows = await db.chat_messages.find({"league_id": league}).to_list(10)
        dm = await db.chat_channels.find_one({"league_id": league, "kind": "dm"})
        return general, rows, dm
    general, rows, dm = run(scenario)
    by_text = {r["content"]: r for r in rows}
    assert set(by_text) == {"Trade processed", "Rename"}, "a message for a channel that does not exist is dropped"
    assert by_text["Trade processed"]["channel_id"] == str(general["_id"]) and by_text["Trade processed"]["is_system"] is True and by_text["Trade processed"]["user_id"] is None
    assert by_text["Rename"]["channel_id"] == str(dm["_id"]) and by_text["Rename"]["metadata"] == {"kind": "rename"}


def test_system_messages_never_break_the_action_that_triggered_them():
    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("database gone")
    asyncio.run(chat_routes.post_system_message(Broken(), "league", "text"))


def test_the_startup_merge_keeps_the_oldest_default_channel_and_moves_everything_onto_it():
    async def scenario(db):
        league = str(ObjectId())
        old = datetime(2026, 1, 1, tzinfo=timezone.utc)
        keeper = (await db.chat_channels.insert_one({"league_id": league, "kind": "channel", "name": "general", "is_default": True, "created_at": old})).inserted_id
        dup = (await db.chat_channels.insert_one({"league_id": league, "kind": "channel", "name": "general", "is_default": True, "created_at": old + timedelta(days=1)})).inserted_id
        await db.chat_messages.insert_many([{"channel_id": str(dup), "content": "moved"}, {"channel_id": str(keeper), "content": "stays"}])
        await db.chat_reads.insert_one({"channel_id": str(dup), "user_id": "u"})
        await db.chat_mutes.insert_one({"channel_id": str(dup), "user_id": "u"})
        stats = await chat_routes.dedupe_dm_channels_and_create_index(db)
        again = await chat_routes.dedupe_dm_channels_and_create_index(db)
        return stats, again, str(keeper), [str(c["_id"]) async for c in db.chat_channels.find({})], [m["channel_id"] async for m in db.chat_messages.find({})], (await db.chat_reads.find_one({}))["channel_id"], (await db.chat_mutes.find_one({}))["channel_id"]
    stats, again, keeper, channels, message_channels, read_channel, mute_channel = run(scenario)
    assert stats["messages_moved"] == 1 and stats["channels_deleted"] >= 1 and stats["pairs_merged"] >= 1
    assert channels == [keeper] and set(message_channels) == {keeper} and read_channel == keeper and mute_channel == keeper
    assert again["channels_deleted"] == 0 and again["messages_moved"] == 0
