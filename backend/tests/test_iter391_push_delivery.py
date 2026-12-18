"""Push delivery: who receives a notification, how messages are batched and trimmed, and when a device token is switched off."""
import asyncio
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from routes import push


class FakeExpo:
    """Stands in for the Expo service; records what would have been sent."""
    sent: list = []
    status = 200
    reply = None
    fail = False

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None):
        if FakeExpo.fail:
            raise RuntimeError("network down")
        FakeExpo.sent.append(json)
        outer = FakeExpo

        class Reply:
            status_code = outer.status
            text = "upstream said no"

            def json(self_inner):
                return {"data": outer.reply(json) if outer.reply else [{"status": "ok"} for _ in json]}
        return Reply()


@pytest.fixture()
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"push_{uuid.uuid4().hex[:10]}"]
    FakeExpo.sent, FakeExpo.status, FakeExpo.reply, FakeExpo.fail = [], 200, None, False
    monkeypatch.setattr(push.httpx, "AsyncClient", FakeExpo)
    monkeypatch.setattr(push, "_deps", {"db": db})
    try:
        yield {"db": db, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def token(db, run, user, n, **extra):
    value = f"ExponentPushToken[{user}-{n}]"
    run(db.push_tokens.insert_one({"user_id": user, "expo_push_token": value, "is_active": True, **extra}))
    return value


def test_only_active_expo_tokens_of_the_named_users_receive_the_message_trimmed_to_fit(world):
    db, run = world["db"], world["run"]
    mine = token(db, run, "u1", 1)
    token(db, run, "u1", 2, is_active=False)
    token(db, run, "u2", 1)
    run(db.push_tokens.insert_one({"user_id": "u1", "expo_push_token": "not-an-expo-token", "is_active": True}))
    result = run(push.send_push(["u1"], "T" * 200, "B" * 500, data={"link": "/x"}))
    assert result["tokens_count"] == 1 and result["tickets"] == [{"status": "ok"}]
    (message,) = FakeExpo.sent[0]
    assert message["to"] == mine and len(message["title"]) == 120 and len(message["body"]) == 240 and message["data"] == {"link": "/x"} and message["priority"] == "high"
    assert run(push.send_push([], "t", "b")) == {"tickets": [], "tokens_count": 0}
    assert run(push.send_push(["nobody"], "t", "b")) == {"tickets": [], "tokens_count": 0} and len(FakeExpo.sent) == 1


def test_many_devices_are_sent_in_batches_of_a_hundred(world):
    db, run = world["db"], world["run"]
    for n in range(230):
        token(db, run, "fan", n)
    assert run(push.send_push(["fan"], "Goal", "scored"))["tokens_count"] == 230
    assert sorted(len(batch) for batch in FakeExpo.sent) == [30, 100, 100]


def test_a_device_expo_says_is_no_longer_registered_is_switched_off_and_left_alone_next_time(world):
    db, run = world["db"], world["run"]
    gone, fine = token(db, run, "u1", 1), token(db, run, "u1", 2)
    FakeExpo.reply = lambda batch: [{"status": "error", "details": {"error": "DeviceNotRegistered"}} if m["to"] == gone else {"status": "ok"} for m in batch]
    run(push.send_push(["u1"], "t", "b"))
    rows = {r["expo_push_token"]: r for r in run(db.push_tokens.find({}).to_list(10))}
    assert rows[gone]["is_active"] is False and rows[gone]["deactivated_at"] and rows[fine]["is_active"] is True
    FakeExpo.sent.clear()
    assert run(push.send_push(["u1"], "t", "b"))["tokens_count"] == 1 and [m["to"] for m in FakeExpo.sent[0]] == [fine]


def test_other_delivery_errors_keep_the_token_and_expo_outages_never_raise(world):
    db, run = world["db"], world["run"]
    token(db, run, "u1", 1)
    FakeExpo.reply = lambda batch: [{"status": "error", "details": {"error": "MessageRateExceeded"}}, "odd-ticket"][:len(batch)]
    run(push.send_push(["u1"], "t", "b"))
    assert run(db.push_tokens.count_documents({"is_active": True})) == 1
    FakeExpo.status = 503
    assert run(push.send_push(["u1"], "t", "b")) == {"tickets": [], "tokens_count": 1}
    FakeExpo.status, FakeExpo.fail = 200, True
    assert run(push.send_push(["u1"], "t", "b")) == {"tickets": [], "tokens_count": 1}
    assert run(push._send_batch([])) == []
    monkey_db = push._deps.pop("db")
    try:
        assert run(push.send_push(["u1"], "t", "b")) == {"tickets": [], "tokens_count": 0}
    finally:
        push._deps["db"] = monkey_db
