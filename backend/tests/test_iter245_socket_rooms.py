"""Socket.IO rooms follow SECURITY.md section 3: members only, deny by default,
and no league-scoped event is broadcast to every connected user."""
import asyncio
import re
from pathlib import Path

import pytest
import socketio

from security_http_fixtures import API_URL, security_db, security_users, private_team  # noqa: F401

BACKEND = Path(__file__).resolve().parent.parent
# Events that carry no league data (public game scores) and so stay global.
GLOBAL_EVENTS = {"live_scoring_update"}


def test_every_emit_is_room_scoped_unless_allowlisted():
    pat = re.compile(r'sio\.emit\(\s*([\'"])(\w+)\1')
    offenders = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND)
        if rel.parts[0] in ("tests", "scripts"):
            continue
        text = path.read_text()
        for m in pat.finditer(text):
            if m.group(2) in GLOBAL_EVENTS:
                continue
            # the call ends at the first line that closes it; look a short way ahead
            depth, i = 0, text.index("(", m.start())
            j = i
            while True:
                depth += text[j] == "("
                depth -= text[j] == ")"
                j += 1
                if depth == 0:
                    break
            if "room=" not in text[i:j] and "to=" not in text[i:j]:
                offenders.append(f"{rel}: {m.group(2)}")
    assert not offenders, f"emits without room= or to=: {offenders}"


async def _client(token):
    c = socketio.AsyncClient(reconnection=False)
    denied = []

    @c.on("room_join_denied")
    async def _d(data):
        denied.append(data["room_id"])

    await c.connect(API_URL, socketio_path="/api/socket.io", auth={"token": token})
    return c, denied


@pytest.mark.asyncio
async def test_league_and_draft_rooms_are_member_only(private_team, security_users, security_db):
    lid = private_team["league_id"]
    draft = security_db.drafts.find_one({"league_id": lid})
    outsider = security_users()
    member_c, member_denied = await _client(private_team["owner"]["access_token"])
    out_c, out_denied = await _client(outsider["access_token"])
    try:
        rooms = [f"league_{lid}"] + ([f"draft_{draft['_id']}"] if draft else [])
        for r in rooms:
            await member_c.emit("join_room", {"room_id": r})
            await out_c.emit("join_room", {"room_id": r})
        await asyncio.sleep(1.0)
        assert not member_denied, member_denied
        assert sorted(out_denied) == sorted(rooms), out_denied
    finally:
        await member_c.disconnect()
        await out_c.disconnect()


@pytest.mark.asyncio
async def test_unknown_namespaces_and_garbage_payloads_are_denied_safely(security_users):
    user = security_users()
    c, denied = await _client(user["access_token"])
    try:
        for room in ("admin", "global", "all", "teamchat_1", "league_", "draft_nope", "user_"):
            await c.emit("join_room", {"room_id": room})
        # malformed payloads must not crash the handler or drop the connection
        for bad in (None, "x", 5, {"room_id": 5}, {"room_id": ["league_1"]}, {}):
            await c.emit("join_room", bad)
            await c.emit("leave_room", bad)
        await asyncio.sleep(1.0)
        assert c.connected
        assert {"admin", "global", "all", "teamchat_1", "league_", "draft_nope", "user_"} <= set(denied), denied
    finally:
        await c.disconnect()
