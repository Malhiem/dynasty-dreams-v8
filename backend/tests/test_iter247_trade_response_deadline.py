"""Every trade can carry a response deadline chosen by the team that sends it.
An unanswered trade expires when the time is up; "indefinite" never does."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401
from services.trade_deadline import DEADLINE_OPTIONS, deadline_fields, is_overdue

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_all_twelve_options_exist_with_the_agreed_lengths():
    assert list(DEADLINE_OPTIONS) == ["30m", "1h", "2h", "4h", "6h", "12h", "1d", "2d", "3d", "5d", "1w", "indefinite"]
    minutes = {k: (v.total_seconds() / 60 if v else None) for k, v in DEADLINE_OPTIONS.items()}
    assert minutes == {"30m": 30, "1h": 60, "2h": 120, "4h": 240, "6h": 360, "12h": 720,
                       "1d": 1440, "2d": 2880, "3d": 4320, "5d": 7200, "1w": 10080, "indefinite": None}


def test_deadline_fields_and_overdue():
    assert deadline_fields(None) == {"response_deadline": "indefinite", "response_expires_at": None}
    f = deadline_fields("2h", NOW)
    assert f["response_expires_at"] == (NOW + timedelta(hours=2)).isoformat()
    with pytest.raises(Exception) as e:
        deadline_fields("45m")
    assert getattr(e.value, "status_code", None) == 400
    trade = {"status": "proposed", **f}
    assert not is_overdue(trade, NOW + timedelta(hours=1, minutes=59))
    assert is_overdue(trade, NOW + timedelta(hours=2))
    assert not is_overdue({**trade, "status": "pending"}, NOW + timedelta(days=9))  # already answered
    assert not is_overdue({"status": "proposed", **deadline_fields("indefinite")}, NOW + timedelta(days=999))


@pytest.fixture
def world(security_db, security_users):
    com, mem = security_users(), security_users()
    league = str(security_db.leagues.insert_one({"name": f"i247 {uuid.uuid4().hex[:6]}",
                                                  "commissioner_id": com["id"], "status": "active"}).inserted_id)
    teams = {k: str(security_db.teams.insert_one({"name": f"i247 {k}", "league_id": league,
                                                   "owner_id": u["id"], "roster": []}).inserted_id)
             for k, u in (("com", com), ("mem", mem))}
    try:
        yield {"league": league, "teams": teams, "com": com, "mem": mem}
    finally:
        security_db.trades.delete_many({"league_id": league})
        security_db.teams.delete_many({"league_id": league})
        security_db.leagues.delete_one({"_id": ObjectId(league)})


def _propose(w, deadline=None, who="mem"):
    to = "com" if who == "mem" else "mem"
    body = {"proposer_team_id": w["teams"][who], "receiver_team_id": w["teams"][to],
            "proposer_assets": [{"type": "pick", "year": 2030, "round": 1}], "receiver_assets": []}
    if deadline is not None:
        body["response_deadline"] = deadline
    return requests.post(f"{API_URL}/api/drafts/{w['league']}/propose-pick-trade", json=body,
                         headers=w[who]["headers"], timeout=20)


def test_pick_trade_stores_each_deadline(world, security_db):
    for key in DEADLINE_OPTIONS:
        r = _propose(world, key)
        assert r.status_code == 200, (key, r.text)
        row = security_db.trades.find_one({"_id": ObjectId(r.json()["trade_id"])})
        assert row["response_deadline"] == key
        assert (row["response_expires_at"] is None) == (key == "indefinite")
    assert _propose(world).json()["response_deadline"] == "indefinite"  # default keeps old behaviour
    assert _propose(world, "45m").status_code == 400


def test_an_overdue_pick_trade_cannot_be_accepted(world, security_db):
    tid = _propose(world, "30m").json()["trade_id"]
    security_db.trades.update_one({"_id": ObjectId(tid)},
                                  {"$set": {"response_expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    r = requests.post(f"{API_URL}/api/drafts/{world['league']}/pick-trade/{tid}/accept",
                      headers=world["com"]["headers"], timeout=20)
    assert r.status_code == 400 and "expired" in r.text
    assert security_db.trades.find_one({"_id": ObjectId(tid)})["status"] == "expired"


def test_editing_gives_the_other_team_a_fresh_clock(world, security_db):
    tid = _propose(world, "1d").json()["trade_id"]
    r = requests.post(f"{API_URL}/api/drafts/{world['league']}/pick-trade/{tid}/edit", headers=world["com"]["headers"],
                      json={"proposer_assets": [{"type": "pick", "year": 2030, "round": 2}], "receiver_assets": [],
                            "response_deadline": "30m"}, timeout=20)
    assert r.status_code == 200, r.text
    row = security_db.trades.find_one({"_id": ObjectId(tid)})
    assert row["response_deadline"] == "30m" and row["awaiting_team_id"] == world["teams"]["mem"]


def test_sweeper_expires_only_overdue_unanswered_trades(world, security_db):
    from motor.motor_asyncio import AsyncIOMotorClient
    from routes.trades import _expire_unanswered_trades
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
    ids = {}
    for name, doc in {
        "overdue": {"status": "proposed", "response_expires_at": past},
        "overdue_pick": {"status": "pending_acceptance", "response_expires_at": past},
        "not_yet": {"status": "proposed", "response_expires_at": future},
        "indefinite": {"status": "proposed", "response_expires_at": None},
        "answered": {"status": "pending", "response_expires_at": past},
    }.items():
        ids[name] = security_db.trades.insert_one({"league_id": world["league"], "response_deadline": "1h", **doc}).inserted_id

    async def run():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await _expire_unanswered_trades(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    asyncio.run(run())
    status = {k: security_db.trades.find_one({"_id": v})["status"] for k, v in ids.items()}
    assert status == {"overdue": "expired", "overdue_pick": "expired", "not_yet": "proposed",
                      "indefinite": "proposed", "answered": "pending"}


def test_regular_and_multi_trades_reject_a_bad_deadline(world):
    for path, body in (("/api/trades", {"league_id": world["league"], "target_team_id": world["teams"]["com"],
                                        "assets_offered": [], "assets_requested": [], "response_deadline": "45m"}),
                       ("/api/trades/multi", {"league_id": world["league"], "parties": [], "response_deadline": "45m"})):
        r = requests.post(f"{API_URL}{path}", json=body, headers=world["mem"]["headers"], timeout=20)
        assert r.status_code in (400, 422), (path, r.status_code)
    r = requests.post(f"{API_URL}/api/trades", headers=world["mem"]["headers"], timeout=20,
                      json={"league_id": world["league"], "target_team_id": world["teams"]["com"],
                            "assets_offered": [], "assets_requested": [], "response_deadline": "45m"})
    assert r.status_code == 400 and "Invalid response deadline" in r.text


def test_an_overdue_regular_trade_cannot_be_accepted_or_countered(world, security_db):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    for action in ("accept", "counter"):
        tid = str(security_db.trades.insert_one({
            "league_id": world["league"], "status": "proposed", "proposer_id": world["mem"]["id"],
            "proposer_team_id": world["teams"]["mem"], "target_team_id": world["teams"]["com"],
            "target_owner_id": world["com"]["id"], "assets_offered": [], "assets_requested": [],
            "response_deadline": "1h", "response_expires_at": past,
        }).inserted_id)
        body = {"action": action, "assets_offered": [{"asset_type": "pick", "year": 2030, "round": 1}], "assets_requested": []}
        r = requests.post(f"{API_URL}/api/trades/{tid}/respond", json=body, headers=world["com"]["headers"], timeout=20)
        assert r.status_code == 400 and "expired" in r.text, (action, r.status_code, r.text)
        assert security_db.trades.find_one({"_id": ObjectId(tid)})["status"] == "expired"
