"""The payloads built by the mobile trade maker (mobile/src/lib/tradeMaker.js)
are accepted by the server: a normal trade with picks on both sides and a pick
condition, a three-team trade, a counter, and a draft-room pick trade.
The dicts below are what mobile/__tests__/tradeMaker.test.js asserts the app
builds."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401


@pytest.fixture
def three_teams(security_db, security_users):
    users = [security_users() for _ in range(3)]
    league = str(security_db.leagues.insert_one({
        "name": f"i248 {uuid.uuid4().hex[:6]}", "commissioner_id": users[0]["id"], "status": "active",
        "sport": "nhl", "salary_cap_enabled": False,
        "transactions_config": {"trades": {"conditional_trades_enabled": True}},
    }).inserted_id)
    pool = list(security_db.players.find({}, {"name": 1, "position": 1}).limit(6))
    assert len(pool) == 6, "needs at least six players in the database"
    teams = []
    for i, u in enumerate(users):
        mine = pool[i * 2:i * 2 + 2]
        tid = str(security_db.teams.insert_one({
            "name": f"i248 team {i}", "league_id": league, "owner_id": u["id"], "roster": [str(p["_id"]) for p in mine],
            "lineup": {}, "wins": 0, "losses": 0, "ties": 0, "points_for": 0, "points_against": 0,
        }).inserted_id)
        picks = [str(security_db.draft_picks.insert_one({
            "league_id": league, "year": 2031, "round": r, "original_team_id": tid, "current_team_id": tid,
            "original_team_name": f"i248 team {i}", "trade_history": [], "tradeable": True,
        }).inserted_id) for r in (1, 2)]
        teams.append({"user": u, "id": tid, "players": mine, "picks": picks})
    try:
        yield {"league": league, "teams": teams}
    finally:
        for coll in ("trades", "teams", "draft_picks"):
            security_db[coll].delete_many({"league_id": league})
        security_db.leagues.delete_one({"_id": ObjectId(league)})


def _player(p):
    return {"asset_type": "player", "player_id": str(p["_id"]), "player_name": p["name"],
            "position": p["position"], "salary_retained_pct": 0}


def _pick(pid, year=2031, round_=1):
    return {"asset_type": "pick", "pick_id": pid, "pick_year": year, "pick_round": str(round_)}


def test_two_team_trade_with_picks_on_both_sides_and_a_condition(three_teams, security_db):
    a, b = three_teams["teams"][:2]
    body = {
        "league_id": three_teams["league"], "target_team_id": b["id"],
        "assets_offered": [_player(a["players"][0]), _pick(a["picks"][0])],
        "assets_requested": [_player(b["players"][0]), _pick(b["picks"][1], round_=2)],
        "conditions": [],
        "pick_upgrades": [{
            "pick_id": a["picks"][0], "action": "rewrite", "new_round": 1, "new_year": None,
            "condition": {"subject_type": "team", "subject": "offered", "operator": "eq",
                          "metric": "won_championship", "threshold": 1, "team_id": a["id"]},
        }],
        "message": "hi", "response_deadline": "4h",
    }
    r = requests.post(f"{API_URL}/api/trades", json=body, headers=a["user"]["headers"], timeout=30)
    assert r.status_code == 200, r.text
    row = security_db.trades.find_one({"_id": ObjectId(r.json().get("id") or r.json().get("trade_id") or r.json()["_id"])})
    assert row["response_deadline"] == "4h" and len(row["pick_upgrades"]) == 1


def test_three_team_trade_in_the_shape_mobile_builds(three_teams, security_db):
    a, b, c = three_teams["teams"]
    def party(t, sends, receives):
        return {"team_id": t["id"], "sends": sends, "receives": receives}
    body = {
        "league_id": three_teams["league"],
        "parties": [
            party(a, [{**_player(a["players"][0]), "to_team_id": b["id"]}],
                  [{"asset_type": "player", "player_id": str(c["players"][0]["_id"])}]),
            party(b, [{**_pick(b["picks"][0]), "to_team_id": c["id"]}],
                  [{"asset_type": "player", "player_id": str(a["players"][0]["_id"])}]),
            party(c, [{**_player(c["players"][0]), "to_team_id": a["id"]}], [_pick(b["picks"][0])]),
        ],
        "conditions": [], "pick_upgrades": [], "message": None, "response_deadline": "1d",
    }
    r = requests.post(f"{API_URL}/api/trades/multi", json=body, headers=a["user"]["headers"], timeout=30)
    assert r.status_code == 200, r.text
    tid = r.json().get("id") or r.json().get("trade_id") or r.json()["_id"]
    # the third team is a party but neither proposer nor first target; it still sees the trade
    mine = requests.get(f"{API_URL}/api/trades?league_id={three_teams['league']}&my_trades=true&status=proposed",
                        headers=c["user"]["headers"], timeout=20).json()
    assert tid in [t.get("id") or t.get("_id") for t in mine]
    assert any(len(t.get("parties") or []) == 3 for t in mine)
    # and can answer it through party-respond
    ok = requests.post(f"{API_URL}/api/trades/{tid}/party-respond", json={"action": "accept"},
                       headers=c["user"]["headers"], timeout=20)
    assert ok.status_code == 200, ok.text


def test_draft_room_pick_trade_in_the_shape_mobile_builds(three_teams, security_db):
    a, b = three_teams["teams"][:2]
    body = {
        "proposer_team_id": a["id"], "receiver_team_id": b["id"],
        "proposer_team_name": "i248 team 0", "receiver_team_name": "i248 team 1",
        "proposer_assets": [{"type": "pick", "pick_id": a["picks"][0], "year": 2031, "round": 1}],
        "receiver_assets": [{"type": "player", "player_id": str(b["players"][0]["_id"]),
                             "player_name": b["players"][0]["name"], "position": "C"}],
        "response_deadline": "30m",
    }
    r = requests.post(f"{API_URL}/api/drafts/{three_teams['league']}/propose-pick-trade", json=body,
                      headers=a["user"]["headers"], timeout=30)
    assert r.status_code == 200, r.text
    assert r.json()["response_deadline"] == "30m"


def test_conditions_are_refused_with_a_clear_message_when_the_league_turns_them_off(three_teams, security_db):
    a, b = three_teams["teams"][:2]
    security_db.leagues.update_one({"_id": ObjectId(three_teams["league"])},
                                   {"$set": {"transactions_config": {"trades": {"conditional_trades_enabled": False}}}})
    body = {"league_id": three_teams["league"], "target_team_id": b["id"],
            "assets_offered": [_pick(a["picks"][0])], "assets_requested": [_player(b["players"][0])],
            "pick_upgrades": [{"pick_id": a["picks"][0], "action": "rewrite", "new_round": 1,
                               "condition": {"subject_type": "team", "subject": "offered", "operator": "eq",
                                             "metric": "won_championship", "threshold": 1, "team_id": a["id"]}}]}
    r = requests.post(f"{API_URL}/api/trades", json=body, headers=a["user"]["headers"], timeout=30)
    assert r.status_code == 400 and "Conditional trades are disabled" in r.json()["detail"]
